"""Evidence-only unloading review. No external side effects and no time-nearest assignment."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
import hashlib
import json
import re

# Names observed on wall signs. Unrecognized destinations are not mismatches.
# More full outlet names can be mapped explicitly in the instance configuration.
SIGNS = frozenset({"隆回", "武冈", "洞口", "城步", "新邵", "北塔区", "大祥区", "双清区", "邵阳县", "五丰铺"})
_CODE = re.compile("[a-zA-Z0-9]{6,32}")
_PLACED = {"drop", "relocate"}
_INVALIDATES = {"move", "pickup", "split", "load", "last_seen", "gap", "relocate", "drop"}
_MAX_PAGES = 100


def _aliases(text):
    result = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        left, sep, right = line.partition("=")
        left, right = left.strip(), right.strip()
        if (not sep or "=" in right or not left or not right or len(left) > 128 or len(right) > 40
                or (left in result and result[left] != right)):
            raise ValueError("ambiguous outlet alias")
        result[left] = right
    return result


def _args(values):
    if not {"code", "day"} <= set(values) <= {"code", "day", "outlet_aliases"}:
        raise ValueError("invalid warehouse arguments")
    if any(not isinstance(v, str) for v in values.values()):
        raise ValueError("invalid warehouse argument type")
    code, day = values["code"].strip().upper(), values["day"]
    if (not code and not day) or (code and not _CODE.fullmatch(code)) or (day and date.fromisoformat(day).isoformat() != day):
        raise ValueError("invalid date or code")
    return code, day, _aliases(values.get("outlet_aliases", ""))


def _read(call, code, day):
    requested, matched, scans = set(), [], []
    if code:
        response = call("business.warehouse-scan-times", {"code": code})
        if response["code"].upper() != code:
            raise ValueError("mismatched lookup")
        requested.add(code)
        for row in response["rows"]:
            raw, main = row["raw_code"].upper(), row["main_tracking"].upper()
            if (not day or row["snapshot_date"] == day) and code in {raw, main}:
                if not _CODE.fullmatch(raw):
                    raise ValueError("invalid scan alias")
                requested.add(raw)
                matched.append(row)
        scans.extend(matched)
    revision = after = 0
    events, ids = [], set()
    first = None
    for _ in range(_MAX_PAGES):
        params = {"codes": sorted(requested), "day": day, "revision": revision, "after": after}
        if first is not None:
            params["as_of"] = first["as_of"]
        data = call("business.warehouse-events", params)
        if first is None:
            first = data
            revision = data["revision"]
        if (data["revision"] != revision or data["as_of"] != first["as_of"] or type(data["has_more"]) is not bool
                or not after <= data["next_cursor"] <= revision):
            raise ValueError("inconsistent observation snapshot")
        for event in data["events"]:
            if event["event_id"] in ids:
                raise ValueError("duplicate observation")
            ids.add(event["event_id"])
            events.append(event)
        scans.extend(data["scans"])
        if not data["has_more"]:
            if data["next_cursor"] != revision:
                raise ValueError("incomplete snapshot")
            return events, scans, requested, matched, first
        if data["next_cursor"] <= after or not data["events"]:
            raise ValueError("missing continuation")
        after = data["next_cursor"]
    raise ValueError("unprocessed evidence remains")


def _point(event):
    return {"event": event["event_id"], "at": event["observed_at"], "camera": event["camera"], "kind": event["kind"],
            "zones": list(event["zone_candidates"]), "link": event["link_type"]}


def _when(event):
    parsed = datetime.fromisoformat(event["observed_at"])
    if parsed.tzinfo is None:
        raise ValueError("camera clock missing timezone")
    return parsed


def _scan_index(rows):
    index = defaultdict(set)
    for row in rows:
        for number in {row["raw_code"], row["main_tracking"]} - {""}:
            index[number.upper(), row["snapshot_date"]].add((row["destination"].strip(), row["scanned_at"]))
    return index


def _identity(event):
    return {("track", event["track_id"])} | (
        {("pallet", event["pallet_id"])} if event.get("pallet_id") else set()
    )


def _timeline(events, limit):
    # Retain both the start and the most recent transitions if a search is very long.
    displayed = events if len(events) <= limit else [events[0], *events[-(limit - 1):]]
    return [_point(item) for item in displayed], len(events) - len(displayed)


def _record(key, history, scans, aliases, disruptions, gaps, detailed):
    code, day = key
    last = history[-1]
    instant = _when(last)
    raw = scans.get(key, set())
    destinations = sorted({name for name, _ in raw if name})
    locations = {aliases.get(name, name) for name in destinations}
    signs = SIGNS | set(aliases.values())
    expected = next(iter(locations)) if len(locations) == 1 and locations <= signs and all(name for name, _ in raw) else ""
    zones = last["zone_candidates"]
    kind = last["kind"]
    place = kind in _PLACED
    same_frame = [e for e in history if _when(e) == instant]
    ambiguous = len({(e["kind"], tuple(e["zone_candidates"]), e.get("pallet_id")) for e in same_frame}) > 1
    later = []
    # A linked but unconfirmed transition can invalidate a location; it can
    # never become a positive destination or a new piece identity.
    for identity in _identity(last):
        candidate = disruptions.get(identity)
        if candidate and _when(candidate) > instant:
            later.append(candidate)
    gap = gaps.get(last["camera"])
    if gap and _when(gap) >= instant:
        later.append(gap)
    if ambiguous:
        zones = []
        state, note = "unknown", "同一时刻有相互冲突的证据，需回看。"
    elif kind == "load":
        state, note = "loaded", "有装车证据，不再沿用原落点。"
    elif later:
        change = max(later, key=_when)
        history = [*history, change]
        state = "unknown"
        note = {
            "gap": "机位采样中断，最后可见位置仅供回看。",
            "last_seen": "后续画面无法继续辨认货物，最后可见位置仅供回看。",
        }.get(change["kind"], "有后续移动或拆托线索，当前去向待核。")
    elif kind == "split":
        state, note = "split", "已拆托，需逐件确认后续去向。"
    elif kind in {"pickup", "move"}:
        state, note = "moving", "正在搬运，尚未确认落点。"
    elif not place:
        state, note = "last_seen", "只确认最后可见位置。"
    elif not zones:
        state, note = "unknown", "没有足够的落区证据。"
    elif len(zones) > 1:
        state, note = "border", "标牌交界，候选区域待现场确认。"
    else:
        state = last["link_type"]
        note = "单件确认落点。" if state == "piece" else "随托确认落点。"
    if not raw:
        note += "未找到同日扫码目的网点。"
    elif not expected:
        note += "目的网点缺失、冲突或尚未匹配现场标牌。"
    alerts = []
    if state in {"piece", "pallet"} and expected and zones[0] in signs and zones[0] != expected:
        alerts.append("疑似错放")
        note += "落点与目的网点不同，请现场核对是否临时借位。"
    path, omitted = _timeline(history, 100 if detailed else 8)
    return {
        "id": hashlib.sha256(f"{day}/{code}".encode()).hexdigest()[:24],
        "code": code, "day": day, "destinations": destinations, "expected": expected,
        "scanned_at": sorted({at for _, at in raw if at})[:8],
        "pallet": last.get("pallet_id") or "", "state": state, "zones": zones,
        "alerts": alerts, "note": note, "path": path, "omitted": omitted,
        "location_event": last["event_id"] if zones else "",
    }


def _review(events, scans, requested, matched, aliases):
    events.sort(key=lambda e: (_when(e), e["event_id"]))
    index = _scan_index(scans)
    histories, gaps, disruptions, candidates = defaultdict(list), {}, {}, {}
    linked_tracks, dates_by_identity = set(), {}
    for event in events:
        code = (event["code"] or "").upper()
        identities = _identity(event)
        if event["kind"] == "gap":
            gaps[event["camera"]] = event
            continue
        if event["link_type"] not in {"piece", "pallet"}:
            if code:
                raise ValueError("unverified code")
            candidates[event["track_id"]] = event
            for identity in identities:
                if event["kind"] in _INVALIDATES:
                    disruptions[identity] = event
            continue
        if not code or not event.get("evidence_ref") or (event["link_type"] == "pallet" and not event["pallet_id"]):
            raise ValueError("missing binding evidence")
        linked_tracks.add(event["track_id"])
        day = event["observed_at"][:10]
        if (code, day) not in index:
            previous = {dates_by_identity[code, identity] for identity in identities if (code, identity) in dates_by_identity}
            if len(previous) == 1:
                day = previous.pop()
        for identity in identities:
            dates_by_identity[code, identity] = day
            if event["kind"] in {"split", "load", "pickup", "move", "relocate"}:
                disruptions[identity] = event
        histories[code, day].append(event)

    records = [_record(key, history, index, aliases, disruptions, gaps, bool(requested))
               for key, history in histories.items()]
    # Require explicit, still-current co-membership. Never create a pallet
    # simply because two pieces were scanned near each other or share a zone.
    pallets = defaultdict(list)
    for record in records:
        if record["pallet"] and record["state"] in {"piece", "pallet", "border", "moving"} and record["expected"]:
            pallets[record["pallet"], record["day"]].append(record)
    for members in pallets.values():
        outlets = sorted({record["expected"] for record in members})
        if len(outlets) > 1:
            for member in members:
                member["alerts"].append("疑似混货")
                member["note"] += "同一托盘有不同目的网点的货物，请现场核对。"
                member["mixed_outlets"] = outlets
                member["mixed_evidence"] = [
                    {"code": m["code"], "expected": m["expected"], "point": m["path"][-1]}
                    for m in members if m["expected"] != member["expected"]
                ][:3]
    if requested:
        records = [row for row in records if row["code"] in requested]
        present = {(r["code"], r["day"]) for r in records}
        for scan in matched:
            code, day = scan["raw_code"].upper(), scan["snapshot_date"]
            if (code, day) in present:
                continue
            present.add((code, day))
            records.append({
                "id": hashlib.sha256(f"{day}/{code}".encode()).hexdigest()[:24],
                "code": code, "day": day, "destinations": sorted({d for d, _ in index[code, day] if d}),
                "expected": "", "pallet": "", "state": "unknown", "zones": [], "path": [], "omitted": 0,
                "scanned_at": sorted({at for _, at in index[code, day] if at})[:8],
                "alerts": [], "note": "只有扫码记录，尚无可核实的货物关联。不能按时间猜测托盘。",
            })
    records.sort(key=lambda row: (bool(row["alerts"]), row["path"][-1]["at"] if row["path"] else "", row["code"]),
                 reverse=True)
    unknown_tracks = [e for key, e in candidates.items() if key not in linked_tracks]
    unknown_tracks.sort(key=_when, reverse=True)
    unresolved = {"border", "unknown", "split", "last_seen", "moving"}
    return {
        "total": len(records), "suspected": sum(bool(row["alerts"]) for row in records),
        "pending": sum(row["state"] in unresolved for row in records),
        "items": records, "unlinked": len(unknown_tracks),
        "candidates": [_point(e) for e in unknown_tracks[:12]] if not requested else [],
        "gaps": [_point(gaps[key]) for key in sorted(gaps)],
    }


def review(call, arguments):
    code, day, aliases = _args(arguments)
    events, scans, requested, matched, snapshot = _read(call, code, day)
    result = _review(events, scans, requested, matched, aliases)
    result.update({"code": code, "day": day, "as_of": snapshot["as_of"],
                   "revision": snapshot["revision"], "last_contact": snapshot["last_contact"]})
    # Keep the preview bounded, count every row first and make omissions explicit.
    size, shown = 0, []
    for row in result["items"]:
        size += len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode())
        if size > 370_000:
            break
        shown.append(row)
    result["items"] = shown
    result["omitted"] = result["total"] - len(shown)
    return result
