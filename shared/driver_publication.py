"""Read the verified daily-sign plugin's published projection without reclassifying bills."""

import hashlib
import json
import re

DELIVERY_CLASSES = ("due", "exempt", "future")


def _object(value):
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise ValueError("missing publication")
    return value


def _check_proofs(run, diagnostics, day):
    count = run["published_rows"]
    if not (
        run["r13_complete"] and run["problems_complete"] and not run["degraded"]
        and run["run_id"] == diagnostics["run_id"]
        and diagnostics["problem_query"]["business_date"] == day
        and diagnostics["problem_query"]["complete"] is True
        and diagnostics["published_rows"] == count
        and diagnostics["persistence_readback"]["verified"] is True
        and diagnostics["persistence_readback"]["publication_sha256"] == run["fingerprint"]
        and re.fullmatch("[0-9a-f]{64}", run["fingerprint"])
    ):
        raise ValueError("unverified source")
    for name in ("sheet_readback", "bitable_readback"):
        proof = diagnostics[name]
        if not (proof["verified"] is True and proof["record_count"] == count
                and re.fullmatch("[0-9a-f]{64}", proof["snapshot_sha256"])):
            raise ValueError("unverified target")
    fmt = diagnostics["sheet_format_readback"]
    if fmt["verified"] is not True or count and not (
        fmt["range"] == f"A2:L{count + 1}"
        and fmt["alert_count"] == diagnostics["alert_rows"]
        and all(re.fullmatch("#[0-9a-fA-F]{6}", fmt[key]) for key in ("alert_background_color", "background_color"))
    ):
        raise ValueError("unverified formatting")
    return fmt


def _verified_rows(rows, run, diagnostics, day):
    if len(rows) != run["published_rows"]:
        raise ValueError("inconsistent count")
    positions = {}
    material = []
    for row in rows:
        entry = _object(row["projection"])
        order, cells = entry["sheetOrder"], entry["sheetCells"]
        if not (
            row["last_seen_r13_at"] == run["started_at"] and entry["day"] == day
            and type(order) is int and 1 <= order <= len(rows) and order not in positions
            and isinstance(cells, list) and len(cells) == 12 and cells[0] == row["tracking_number"]
            and entry["signClass"] in (*DELIVERY_CLASSES, "pickup", "")
            and entry["sheetColor"] in ("red", "yellow", "")
        ):
            raise ValueError("inconsistent publication")
        positions[order] = {
            "published": True, "sheetCells": cells, "sheetOrder": order,
            "signClass": entry["signClass"], "sheetColor": entry["sheetColor"],
        }
        # Mirror the plugin's canonical snapshot_fingerprint wire representation.
        material.append(json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    digest = hashlib.sha256("\n".join(sorted(material)).encode("utf-8")).hexdigest()
    if digest != diagnostics["driver_publication_sha256"]:
        raise ValueError("publication digest mismatch")
    result = {item["sheetCells"][0]: item for _, item in sorted(positions.items())}
    if len(result) != len(rows) or sum(item["sheetColor"] == "red" for item in result.values()) != diagnostics["alert_rows"]:
        raise ValueError("inconsistent publication totals")
    return result


def load_publication(cur, now, *, locking=False):
    """Return one Beijing-day release, never a previous success paired with a newer ledger.

    Callers making a claim or exposing a number use current reads in their transaction.
    The plugin commits the ledger *before* publishing and verifying both Feishu targets.
    """
    day = now.date().isoformat()
    meta = dict(state="unavailable", day=day, at="", message="今日应签尚未同步，请稍后刷新", redColor="", yellowColor="")
    lock = " FOR SHARE" if locking else ""
    cur.execute("""SELECT run_id,started_at,completed_at,status,degraded,r13_complete,problems_complete,
                          published_rows,fingerprint,diagnostics_json
                   FROM daily_sign_sync_runs ORDER BY id DESC LIMIT 1""" + lock)
    run = cur.fetchone()
    if not run or run["started_at"].date() != now.date():
        return meta, {}
    if run["status"] == "running":
        return dict(meta, state="syncing", message="应签同步尚未核验完成，请稍后刷新或联系办公室"), {}
    completed = run["completed_at"]
    if run["status"] != "success" or not completed or not run["started_at"] <= completed <= now.replace(tzinfo=None):
        return dict(meta, message="本次应签同步未成功，请联系办公室核实"), {}
    try:
        diagnostics = _object(run["diagnostics_json"])
        fmt = _check_proofs(run, diagnostics, day)
        cur.execute("""SELECT tracking_number,last_seen_r13_at,
                              calculation_trace->'$.driver_publication' AS projection
                       FROM daily_sign_ledger WHERE r13_current=1""" + lock)
        orders = _verified_rows(cur.fetchall(), run, diagnostics, day)
    except (ValueError, KeyError, TypeError):
        return dict(meta, message="应签发布记录不完整或与飞书核验结果不符，请联系办公室"), {}
    return dict(meta, state="ready", at=str(completed), message="",
                redColor=fmt.get("alert_background_color", ""), yellowColor=fmt.get("background_color", "")), orders
