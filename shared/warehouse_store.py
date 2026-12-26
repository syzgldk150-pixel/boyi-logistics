"""MySQL event persistence. Callers own the transaction and connection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from typing import Any

from shared.warehouse_contract import LOCAL, encode, stamp, validate

MAX_DAYS = 60
MAX_BATCH = 100
MAX_BODY = 256 * 1024


class EventConflict(ValueError):
    """An immutable id cannot be reassigned to different evidence."""


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("事件内容含重复键")
    return result


def parse_batch(body: bytes, *, now: datetime) -> list[dict[str, Any]]:
    if not 0 < len(body) <= MAX_BODY:
        raise ValueError("事件批次大小无效")
    envelope = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
    if (not isinstance(envelope, dict) or envelope.keys() != {"schema_version", "events"}
            or type(envelope["schema_version"]) is not int or envelope["schema_version"] != 1
            or not isinstance(envelope["events"], list) or len(envelope["events"]) > MAX_BATCH):
        raise ValueError("事件批次无效")
    result, seen = [], set()
    for item in envelope["events"]:
        event = validate(item)
        # Refuse broken clocks. Do not coerce a missing timestamp or an old date to now.
        observed = datetime.fromisoformat(event["observed_at"])
        if observed > now + timedelta(minutes=5) or observed.date() < now.astimezone(LOCAL).date() - timedelta(days=MAX_DAYS):
            raise ValueError("事件时间超出可查询范围")
        if event["event_id"] in seen:
            raise ValueError("本批次事件编号重复")
        seen.add(event["event_id"])
        result.append(event)
    return result


def accept_events(connection, events: list[dict[str, Any]]) -> None:
    """One atomic batch. A repeat succeeds only with identical normalized content."""
    with connection.cursor() as cur:
        # Lock the station before assigning event sequence numbers. Otherwise
        # concurrent batches could commit out of order below an issued cursor.
        # A rejected batch rolls back the heartbeat in this same transaction.
        cur.execute(
            """INSERT INTO warehouse_sync_status (station, last_contact_utc) VALUES (1, UTC_TIMESTAMP(3))
               ON DUPLICATE KEY UPDATE last_contact_utc=GREATEST(last_contact_utc, UTC_TIMESTAMP(3))"""
        )
        if events:
            rows, hashes = [], {}
            for event in sorted(events, key=lambda e: e["event_id"]):
                content = encode(event)
                digest = hashlib.sha256(content.encode("utf-8")).digest()
                hashes[event["event_id"]] = digest
                rows.append((
                    event["event_id"], event["track_id"], event["pallet_id"],
                    event["code"].upper() if event["code"] else None,
                    datetime.fromisoformat(event["observed_at"]).astimezone(LOCAL).replace(tzinfo=None),
                    event["camera"], event["kind"], content, digest,
                ))
            cur.executemany(
                """INSERT INTO warehouse_observations
                   (event_id, track_id, pallet_id, code, observed_local, camera, kind, payload, content_hash, received_utc)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(3))
                   ON DUPLICATE KEY UPDATE event_id = event_id""", rows,
            )
            placeholders = ",".join(["%s"] * len(hashes))
            cur.execute(
                f"SELECT event_id,content_hash FROM warehouse_observations WHERE event_id IN ({placeholders}) FOR UPDATE",
                tuple(hashes),
            )
            if hashes != {r["event_id"]: r["content_hash"] for r in cur.fetchall()}:
                raise EventConflict("事件编号已用于其他证据")


def sync_status(connection) -> dict:
    with connection.cursor() as cur:
        cur.execute("""SELECT (SELECT MAX(seq) FROM warehouse_observations) AS revision,
                           (SELECT last_contact_utc FROM warehouse_sync_status WHERE station=1) AS last_contact,
                           UTC_TIMESTAMP(3) AS current_utc""")
        row = cur.fetchone()
    contact = row["last_contact"]
    return {
        "revision": int(row["revision"] or 0),
        "last_contact": stamp(contact.replace(tzinfo=timezone.utc)) if contact else None,
        "as_of": stamp(row["current_utc"].replace(tzinfo=timezone.utc)),
    }


PAGE_SIZE = 250


def _tool_event(event: dict) -> dict:
    # Warehouse-local references may include a URI-like prefix. Only stable
    # joins are needed outside the journal. Playback uses camera + wall time.
    item = dict(event)
    item["link_type"] = item.pop("association")
    for field in ("event_id", "track_id", "pallet_id", "evidence_ref"):
        if item.get(field):
            item[field] = hashlib.sha256(item[field].encode("ascii")).hexdigest()
    return item


def _scan_rows(cur, events: list[dict]) -> list[dict]:
    """Only exact observed barcodes and their scan records, never a nearest-time join."""
    codes = sorted({event["code"].upper() for event in events if event["code"]})
    if not codes:
        return []
    marks = ",".join(["%s"] * len(codes))
    cur.execute(
        f"""SELECT snapshot_date, raw_code, code_type, main_tracking, destination, scanned_at
            FROM scan_codes
            WHERE snapshot_date >= %s AND (raw_code IN ({marks}) OR main_tracking IN ({marks}))
            ORDER BY snapshot_date, scanned_at, raw_code LIMIT 2001""",
        (min(e["observed_at"][:10] for e in events) if events else None, *codes, *codes),
    )
    rows = cur.fetchall()
    if len(rows) > 2000:
        raise ValueError("本批扫码明细超过上限，请按单核查")
    return [
        {key: str(row[key]) if row[key] is not None else ""
         for key in ("snapshot_date", "raw_code", "code_type", "main_tracking", "destination", "scanned_at")}
        for row in rows
    ]


def observation_page(connection, *, day: str, codes: list[str], after: int, revision: int,
                     as_of: str = "") -> dict:
    """Consistent upper sequence, keyset traversal and explicit evidence links across days.

    A day's observations seed its tracks and pallets. A second move after midnight
    must remain visible. A code query can look back across the full scan window.
    The plugin, not this port, decides what counts as current or suspicious.
    """
    from datetime import date
    from shared.warehouse_contract import CODE

    status = sync_status(connection)
    current = datetime.fromisoformat(status["as_of"])
    earliest = current.date() - timedelta(days=MAX_DAYS)
    if (not isinstance(day, str) or (not day and not codes)
            or not isinstance(codes, list) or len(codes) > 501
            or any(not isinstance(code, str) or not CODE.fullmatch(code) for code in codes)
            or type(after) is not int or type(revision) is not int
            or not 0 <= after <= revision <= status["revision"]):
        raise ValueError("查询范围无效")
    # Received times and the recorder's wall clock can differ. An observation
    # that becomes visible while we page must wait for the next fresh query.
    if after and not as_of:
        raise ValueError("续查缺少原始查询时刻")
    if as_of:
        if not isinstance(as_of, str) or not revision or stamp(as_of) != as_of:
            raise ValueError("查询时刻无效")
        cutoff = datetime.fromisoformat(as_of)
        if cutoff > current or cutoff.date() < earliest:
            raise ValueError("查询时刻超出允许范围")
        current = cutoff
        status["as_of"] = as_of
    start = date.fromisoformat(day) if day else earliest
    if not earliest <= start <= current.date() or (day and start.isoformat() != day):
        raise ValueError("查询日期超出扫码记录范围")
    end = start + timedelta(days=1) if day else current.date() + timedelta(days=1)
    bound = revision or status["revision"]
    status["revision"] = bound
    filters = ""
    aliases = tuple(sorted({code.upper() for code in codes}))
    if aliases:
        filters = " AND code IN (" + ",".join(["%s"] * len(aliases)) + ")"
    # An unlinked gap is coverage evidence only. It is never returned as a
    # positive barcode match, and cannot create a made-up pallet membership.
    with connection.cursor() as cur:
        cur.execute(
            f"""WITH seed AS (
                    SELECT DISTINCT track_id, pallet_id FROM warehouse_observations
                    WHERE seq <= %s AND observed_local >= %s AND observed_local < %s
                      AND observed_local <= %s {filters}
                )
                SELECT seq, payload FROM warehouse_observations AS obs
                WHERE seq > %s AND seq <= %s AND observed_local >= %s AND observed_local <= %s
                  AND (obs.track_id IN (SELECT track_id FROM seed)
                       OR (obs.pallet_id IS NOT NULL AND obs.pallet_id IN
                           (SELECT pallet_id FROM seed WHERE pallet_id IS NOT NULL))
                       OR (obs.kind='gap' AND EXISTS(SELECT 1 FROM seed)))
                ORDER BY seq LIMIT %s""",
            (bound, start, end, current.replace(tzinfo=None), *aliases, after, bound,
             start, current.replace(tzinfo=None), PAGE_SIZE + 1),
        )
        rows = list(cur.fetchall())
        events = [validate(json.loads(r["payload"])) for r in rows[:PAGE_SIZE]]
        scans = _scan_rows(cur, events)
    return {
        **status, "events": [_tool_event(e) for e in events], "scans": scans, "has_more": len(rows) > PAGE_SIZE,
        "next_cursor": int(rows[PAGE_SIZE - 1]["seq"]) if len(rows) > PAGE_SIZE else bound,
    }
