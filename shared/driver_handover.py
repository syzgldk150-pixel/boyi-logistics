"""Station-day delivery handoff. Never infer that cargo is still in the warehouse from a missing photo."""

import datetime as dt
import re
from collections import defaultdict

from shared.driver_dispatch import BUSY, PROBLEM_TYPES, ZONE, assign, check, event, rows

ACTIVE_SECONDS = 90
PHOTO = ("later", "pending")


def _utc(now):
    return now.astimezone(dt.timezone.utc).replace(tzinfo=None)


def _mark(cur, task, state, reason, actor="system"):
    no = task["tracking_number"]
    cur.execute(
        "UPDATE driver_tasks SET handover=%s,handover_reason=%s WHERE tracking_number=%s",
        (state, reason, no),
    )
    if state != "closed":
        event(cur, actor, "handover", no, reason, driver=task["driver_id"], revision=task["revision"])


def _return(cur, row, actor, detail):
    assign(cur, row, None)
    event(cur, actor, "day_release", row["no"], detail, driver=row["driverId"], revision=row["version"])


def _settle(cur, tasks, online=()):
    """Caller holds the task locks. Each assignment can leave this state only once."""
    if not tasks:
        return
    by_no = {r["no"]: r for r in rows(cur, numbers=[t["tracking_number"] for t in tasks])}
    for task in tasks:
        no = task["tracking_number"]
        row = by_no.get(no)
        if not row or row["version"] != task["revision"] or row["driverId"] != task["driver_id"]:
            _mark(cur, task, "unknown", "派送范围变化，请办公室核实")
            continue
        if row["signed"]:
            _mark(cur, task, "closed", "")
            continue
        if row["proof"] or row["retakeReason"] or task["delivery_progress"] in PHOTO:
            reason = "签收照片待核" if row["proof"] else "已送，签收照待补传或重拍"
            _mark(cur, task, "delivered", reason)
            continue
        # A confirmed non-delivery can relinquish custody before today's first publication.
        # Only a verified release can make it claimable. Known withdrawals stay with the office.
        if row["reviewReason"]:
            _mark(cur, task, "unknown", row["reviewReason"])
            continue
        issue = row["issue"]
        if (issue in PROBLEM_TYPES or (not issue and no in online)) and (
            task["claimed_day"] and (row["arrived"] or 0) > 0
            and row["print"] not in (*BUSY, "unknown") and not row["detailError"]
        ):
            cur.execute(
                """SELECT 1 FROM driver_events e JOIN driver_problem_reports p ON p.event_id=e.id
                   WHERE e.tracking_number=%s AND e.task_driver_id=%s AND e.task_revision=%s
                   AND p.state NOT IN ('verified','closed') LIMIT 1 FOR UPDATE""",
                (no, task["driver_id"], task["revision"]),
            )
            blocked = cur.fetchone()
            if issue and not blocked:
                # A stale label or a closed report alone cannot confirm non-delivery.
                cur.execute(
                    """SELECT e.detail,p.state,p.driver_confirmed FROM driver_events e
                       LEFT JOIN driver_problem_reports p ON p.event_id=e.id WHERE e.tracking_number=%s
                       AND e.task_driver_id=%s AND e.task_revision=%s AND e.action IN ('contact','issue','resolve')
                       ORDER BY e.id DESC LIMIT 1""", (no, task["driver_id"], task["revision"]),
                )
                last = cur.fetchone()
                blocked = not (last and last["detail"] == issue and last["state"] == "verified"
                               and last["driver_confirmed"])
            if not blocked:
                _return(cur, row, "system", issue or "跨天确认未送达")
                continue
        reason = issue or ("派送范围或运单信息变化，请办公室核实" if row["detailError"] else "送达状态不明，请办公室核实")
        _mark(cur, task, "unknown", reason)


def settle_day(db, now=None):
    """Run from the existing 15-second job. Catch up after downtime without replaying external calls."""
    now = now or dt.datetime.now(ZONE)
    # A foreground phone spanning midnight gets one sync to report the final disposition.
    with db() as cur:
        cur.execute(
            """SELECT tracking_number,driver_id,revision,claimed_day,delivery_progress
               FROM driver_tasks WHERE driver_id IS NOT NULL AND handover=''
               AND (claimed_day<%s OR claimed_day IS NULL)
               AND (seen_at IS NULL OR seen_at<=%s OR delivery_progress<>'undelivered' OR proof_id IS NOT NULL)
               ORDER BY claimed_day,tracking_number LIMIT 50 FOR UPDATE SKIP LOCKED""",
            (now.date(), _utc(now) - dt.timedelta(seconds=ACTIVE_SECONDS)),
        )
        _settle(cur, cur.fetchall())


def progress(cur, driver, data, now):
    """Reconcile the active device's snapshot without trusting its date for ownership."""
    entries = data.get("progress", [])
    check(isinstance(entries, list) and len(entries) <= 1000, "派送进度数量不符")
    if not entries:
        return
    entries_by_no = {}
    for entry in entries:
        check(isinstance(entry, dict) and isinstance(entry.get("no"), str)
              and re.fullmatch(r"[A-Z0-9-]{5,40}", entry["no"]) and entry["no"] not in entries_by_no
              and type(entry.get("version")) is int
              and entry.get("status") in (*PHOTO, "undelivered", "unknown", "undo"), "派送进度无效")
        entries_by_no[entry["no"]] = entry
    before = now.date() - dt.timedelta(days=1)
    same_day = data.get("day") == str(now.date())
    observed = data.get("observedAt")
    crossing = (same_day and data.get("previousDay") == str(before)
                and (now - now.replace(hour=0, minute=0, second=0, microsecond=0)).total_seconds() <= ACTIVE_SECONDS
                and type(observed) is int and 0 <= int(now.timestamp() * 1000) - observed <= ACTIVE_SECONDS * 1000)
    cur.execute(
        """SELECT tracking_number,driver_id,revision,claimed_day,delivery_progress,seen_at,handover,proof_id
           FROM driver_tasks WHERE driver_id=%s AND handover IN ('','unknown')
           AND tracking_number IN (""" + ",".join(["%s"] * len(entries_by_no)) +
        ") ORDER BY tracking_number FOR UPDATE", (driver, *entries_by_no),
    )
    groups = defaultdict(list)
    crossing_tasks, online = [], set()
    for task in cur.fetchall():
        no = task["tracking_number"]
        entry = entries_by_no[no]
        if task["revision"] != entry["version"] or task["proof_id"]:
            continue
        old, status = task["delivery_progress"], entry["status"]
        if task["handover"]:
            if status in PHOTO:
                _mark(cur, task, "delivered", "原司机已送，等待补传签收照")
            continue
        if task["claimed_day"] != now.date():
            if status in PHOTO:
                _mark(cur, task, "delivered", "已送，等待补传签收照")
                continue
            if (crossing and task["claimed_day"] == before and status == old == "undelivered"
                    and task["seen_at"] and 0 <= (_utc(now) - task["seen_at"]).total_seconds() <= ACTIVE_SECONDS):
                online.add(no)
            crossing_tasks.append(task)
            continue
        if not same_day and status not in PHOTO:
            continue
        if status == "undo":
            status = "unknown"
        elif old in PHOTO and status not in PHOTO:
            continue
        if old != status and (old in PHOTO or status in PHOTO):
            event(cur, f"driver:{driver}", "delivery_mark", no,
                  "恢复派送" if status not in PHOTO else "已送待补拍" if status == "later" else "签收照待传",
                  driver=driver, revision=task["revision"])
        groups[status].append(no)
    for status, numbers in groups.items():
        cur.execute(
            "UPDATE driver_tasks SET delivery_progress=%s,seen_at=%s WHERE driver_id=%s AND tracking_number IN ("
            + ",".join(["%s"] * len(numbers)) + ")", (status, _utc(now), driver, *numbers),
        )
    _settle(cur, crossing_tasks, online)


def office_tasks(cur, driver, today):
    # Identifiers only: keep a channel for a late photo without returning an actionable card.
    cur.execute(
        """SELECT t.tracking_number no,t.revision version FROM driver_tasks t
           LEFT JOIN daily_sign_ledger d ON t.tracking_number=d.tracking_number
           LEFT JOIN driver_proofs p ON p.id=t.proof_id
           WHERE t.driver_id=%s AND t.handover<>'closed'
           AND (t.handover<>'' OR t.claimed_day<>%s OR t.claimed_day IS NULL)
           AND COALESCE(t.details->>'$.signed','false')<>'true' AND COALESCE(d.tms_signed,0)=0
           AND d.r13_sign_at IS NULL AND p.signed_at IS NULL AND COALESCE(p.state,'')<>'signed'
           AND NOT EXISTS (SELECT 1 FROM waybill_sign_events s WHERE s.tracking_number=t.tracking_number
               AND s.is_main_waybill=1 AND s.scan_type='签收'
               AND s.scanned_at>=COALESCE(d.first_arrival_date,'1000-01-01'))
           ORDER BY t.tracking_number""", (driver, today),
    )
    return list(cur.fetchall())


def decide(cur, row, data, actor):
    """The desk may verify delivery, but a desk decision never asserts a Ronghui signature."""
    state = row["handover"]
    check(state and not row["signed"] and data.get("handover") == state and "proofId" in data
          and data["proofId"] == row["proofId"], "交接状态已变化，请刷新")
    no = row["no"]
    decision = data.get("decision")
    if decision == "return":
        check(row["canReturn"], "已交照片、已送达或派送条件有变化，不能退回")
        _return(cur, row, actor, "办公室确认未送达")
        return
    if decision == "delivered":
        check(state == "unknown", "已标记送达，请刷新")
        note = "办公室确认已送，待核实签收"
        cur.execute("UPDATE driver_tasks SET handover='delivered',handover_reason=%s WHERE tracking_number=%s",
                    (note, no))
    else:
        check(decision == "verify" and not row["proofId"], "请核对签收照片状态")
        note = "办公室申请只回查融辉签收"
        cur.execute("""UPDATE driver_tasks SET details=JSON_REMOVE(COALESCE(details,JSON_OBJECT()),
                       '$.sign_attempt_at', '$.sign_error') WHERE tracking_number=%s""", (no,))
    event(cur, actor, "handover", no, note, driver=row["driverId"], revision=row["version"])
