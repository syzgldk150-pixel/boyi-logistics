"""Aggregate the canonical publisher history, separating transport trials and release modes."""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
import re
import statistics

HISTORY = Path(__file__).resolve().parents[1] / "deploy/state/publish_timings.jsonl"
SCOPES = {"agent", "console", "shared"}


def distribution(samples):
    values = sorted(samples)
    if not values or any(type(value) is not int or value < 0 for value in values):
        raise ValueError("invalid counters")
    return {"n": len(values), "min": values[0], "median": statistics.median(values),
            "max": values[-1], "p95": values[math.ceil(.95 * len(values)) - 1] if len(values) >= 20 else None}


def _scope(record):
    # One maintenance operation may finish its first target and fail on
    # the second. Its total covers the selected scope, including the failure.
    scopes = record.get("selected_targets") or record.get("completed_targets") or []
    if not scopes:
        scopes = [item["phase"].removeprefix("sync_scope:") for item in record["timings"]
                  if item["phase"].startswith("sync_scope:")]
    if not isinstance(scopes, list) or not set(scopes).issubset(SCOPES):
        raise ValueError("unexpected target")
    return "shared" if "shared" in scopes else "+".join(sorted(set(scopes))) or "unknown"


def _group(row):
    dimensions = (
        (row.get("operation"), {"publish", "rollback", "prepare", "resolve", "transport-trial"}),
        (row.get("mode"), {"normal", "emergency", "trial"}),
        (row.get("effective_strategy", row.get("strategy")), {"auto", "bluegreen", "maintenance", "transport"}),
        (row.get("outcome"), {"failed", "success", "prepared", "transport-verified", "unchanged",
                              "completed-memory-warning", "restored"}),
        (row.get("tailscale"), {"direct", "relay", "unknown"}),
    )
    values = [value if value in allowed else "unknown" for value, allowed in dimensions]
    kind = row.get("builder", {}).get("input_kind")
    if kind not in ("full", "delta"):
        phases = {item["phase"] for item in row["timings"]}
        kind = "scp" if "upload" in phases else "builder_unknown" if "builder_input" in phases else "unknown"
    return (*values, kind, _scope(row))


def summarize(lines):
    seen = set()
    groups = defaultdict(lambda: defaultdict(list))
    duplicates = 0
    for line in lines:
        if not line.strip():
            continue
        row = json.loads(line)
        key = json.dumps(row, sort_keys=True, separators=(",", ":"))
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        counters = groups[_group(row)]
        counters["total_ms"].append(row["total_ms"])
        for key in ("archive_bytes", "minimum_available_mib"):
            if key in row:
                counters[key].append(row[key])
        for field, value in row.get("slot_memory", {}).items():
            if re.fullmatch(r"(?:agent|console)_[ab]_(?:rss_hwm|pss_max)_kib|start_mib|end_mib|samples|swap_max_kib|sampling_error",
                            field):
                counters["slot_" + field].append(value)
        # Multiple sequential maintenance targets can repeat a phase. Count
        # one sample per release, not one release per child operation.
        phase_totals = defaultdict(int)
        for item in row["timings"]:
            phase = item["phase"]
            if not re.fullmatch(r"[a-z_:]{1,96}", phase):
                raise ValueError("unexpected phase")
            for field, suffix in (("elapsed_ms", "_ms"), ("bytes", "_bytes")):
                if field == "bytes" and field not in item:
                    continue
                value = item[field]
                if type(value) is not int or value < 0:
                    raise ValueError("invalid timing")
                phase_totals[phase + suffix] += value
        for phase, value in phase_totals.items():
            counters[phase].append(value)
    labels = ("operation", "mode", "strategy", "outcome", "probe_route", "transfer", "scope")
    reports = []
    for key, columns in sorted(groups.items()):
        metrics = {k: distribution(v) for k, v in columns.items()}
        group = {**dict(zip(labels, key)), "metrics": metrics}
        if (group["operation"] in ("publish", "rollback") and group["strategy"] == "bluegreen"
                and group["outcome"] in ("success", "completed-memory-warning")):
            # Missing ACKs can disproportionately hide the slowest transfers.
            missing = len(columns["total_ms"]) - len(columns.get("handover_ms", []))
            group["missing_handover_samples"] = missing
            if missing and "handover_ms" in metrics:
                metrics["handover_ms"]["p95"] = None
        reports.append(group)
    return {"unique": len(seen), "duplicates": duplicates, "groups": reports}


def main() -> int:
    try:
        if HISTORY.is_symlink() or not HISTORY.is_file():
            raise ValueError("missing timing history")
        with HISTORY.open(encoding="utf-8-sig") as source:
            report = summarize(source)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        print(json.dumps({"timings": "unavailable"}))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
