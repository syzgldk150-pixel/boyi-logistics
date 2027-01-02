"""Single-consumer delivery jobs. Commit intent before work. Never replay an uncertain write."""

import asyncio
import datetime as dt
import json
import logging
import time
import uuid
from contextlib import closing, contextmanager
from functools import partial

from pymysql.cursors import DictCursor

from agent.driver_fees import calculate
from agent.driver_reports import process_report
from agent.release_activity import activity, scheduled
from agent.tms_runtime import driver_delivery as tms
from shared import read_performance
from shared.driver_handover import settle_day
from shared.driver_dispatch import DriverError, check, complete, current, detail_failures, event, lock_task, rows, settings
from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID


@contextmanager
def transaction(factory):
    with factory() as con:
        con.begin()
        try:
            with con.cursor(DictCursor) as cur:
                yield cur
            con.commit()
        except BaseException:
            con.rollback()
            raise


def check_job(cur, job, *, printing):
    """Validate a locked job against its owner, current station assignment and settings."""
    no = job["tracking_number"]
    row = current(cur, no, job["revision"], job["driver_id"], office=job["state"] == "verify")
    job.update(name=row["name"], total=row["total"])
    if job["state"] != "verify":
        cur.execute(
            "SELECT id FROM finance_delivery_drivers WHERE id=%s AND status='active'", (job["driver_id"],)
        )
        check(cur.fetchone() and not row["signed"] and not row["issue"], "司机停用、已签收或派送异常")
        if printing:
            check(row["print"] == "waiting" and not row["proof"] and not row["later"], "运单已变化，未打印")
        else:
            check(
                settings(cur)["automatic"]
                and job["verified_code"]
                and row["proofId"] == job["id"]
                and complete(row)
                and not row["partialClaim"]
                and row["receipt"] is bool(job["receipt_image"]),
                "自动提交关闭或单据条件变化，需核实",
            )
            cur.execute("""SELECT actor FROM driver_events WHERE action='review_sign' AND tracking_number=%s
                AND task_driver_id=%s AND task_revision=%s LIMIT 1""", (no, job["driver_id"], job["revision"]))
            review = cur.fetchone()
            if review:
                check(row["published"] and not row["arrivalReview"] and not row["detailError"]
                      and not job["signed_at"] and not job["receipt_at"], "复核后的派送条件已变化，请办公室核实")
                job["reviewer"] = review["actor"]
    return row


def reserve(db, kind):
    printing = kind == "print"
    with db() as cur:
        if printing:
            cur.execute("""UPDATE driver_print_jobs j JOIN driver_tasks t ON j.tracking_number=t.tracking_number
                AND j.revision=t.revision SET j.state='unknown',t.print_state='unknown',j.reason='超时，请先核对出纸'
                WHERE j.state='sending' AND j.updated_at<NOW()-INTERVAL 5 MINUTE""")
            cur.execute(
                "SELECT * FROM driver_print_jobs WHERE state='waiting' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED"
            )
        else:
            cur.execute("""UPDATE driver_proofs SET state='unknown',reason='提交超时，请核实，未自动重提'
                WHERE state='sending' AND updated_at<NOW()-INTERVAL 5 MINUTE""")
            cur.execute("""SELECT * FROM driver_proofs WHERE state IN ('ready','verify')
                ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED""")
        job = cur.fetchone()
        if not job:
            # A rejected candidate is not an empty queue.
            read_performance.count("driver_print_empty" if printing else "driver_sign_empty")
            return None
        no = job["tracking_number"]
        try:
            check_job(cur, job, printing=printing)
        except DriverError as exc:
            if printing:
                cur.execute("UPDATE driver_print_jobs SET state='failed',reason=%s WHERE id=%s", (str(exc), job["id"]))
                cur.execute(
                    "UPDATE driver_tasks SET print_state='failed' WHERE tracking_number=%s AND revision=%s",
                    (no, job["revision"]),
                )
            else:
                cur.execute("UPDATE driver_proofs SET state='review',reason=%s WHERE id=%s", (str(exc), job["id"]))
            return None
        if printing:
            cur.execute("UPDATE driver_print_jobs SET state='sending' WHERE id=%s", (job["id"],))
            cur.execute("UPDATE driver_tasks SET print_state='sending' WHERE tracking_number=%s", (no,))
        else:
            cur.execute("UPDATE driver_proofs SET state='sending' WHERE id=%s", (job["id"],))
        return job


def finish(db, kind, job, result):
    no = job["tracking_number"]
    state = result.get("state", "unknown")
    reason = result.get("reason", "")
    with db() as cur:
        if kind == "print":
            cur.execute(
                "UPDATE driver_print_jobs SET state=%s,reason=%s WHERE id=%s AND state='sending'",
                (state, reason, job["id"]),
            )
            if cur.rowcount:
                cur.execute(
                    "UPDATE driver_tasks SET print_state=%s WHERE tracking_number=%s AND revision=%s",
                    (state, no, job["revision"]),
                )
        else:
            cur.execute(
                """UPDATE driver_proofs SET state=%s,reason=%s,signed_at=IF(%s,NOW(),signed_at),
              receipt_at=IF(%s,NOW(),receipt_at) WHERE id=%s AND state='sending'""",
                (state, reason, bool(result.get("signed")), bool(result.get("received")), job["id"]),
            )
            if cur.rowcount and result.get("signed") and result.get("signed_day"):
                cur.execute(
                    """UPDATE driver_tasks SET signed_day=%s WHERE tracking_number=%s
                       AND proof_id=%s AND revision=%s AND driver_id=%s""",
                    (result["signed_day"], no, job["id"], job["revision"], job["driver_id"]),
                )
        event(
            cur,
            "driver:" + str(job["driver_id"]),
            kind + "_result",
            no,
            state + " " + reason,
            driver=job["driver_id"],
            revision=job["revision"],
        )


@scheduled("driver_job")
async def run_once(db, invocations, kind):
    job = await asyncio.to_thread(reserve, db, kind)
    if not job:
        return False
    await execute_reserved(db, invocations, kind, job)
    return True


def invocation_id(kind, job):
    return uuid.uuid5(uuid.NAMESPACE_URL, "driver/" + kind + "/" + str(job["id"]))


async def execute_reserved(db, invocations, kind, job, *, strict_release=False):
    """Run a committed sending job under the caller's release admission."""
    read_performance.count("driver_print_claimed" if kind == "print" else "driver_sign_claimed")
    no = job["tracking_number"]
    request_id = invocation_id(kind, job)

    def accepted():
        # Keep the busy state (no reprints) while exposing the Windows receipt
        # through the existing printReason projection, before the TMS roundtrip.
        with db() as cur:
            cur.execute(
                "UPDATE driver_print_jobs SET reason=%s WHERE id=%s AND state='sending'",
                ("打印机已接收，正在核对融辉打印次数", job["id"]),
            )

    async def execute():
        try:
            if kind == "print":
                return await asyncio.to_thread(tms.print_one, no, job=request_id.hex, accepted=accepted)
            if job["state"] == "verify":
                return await asyncio.to_thread(tms.verify, no, bool(job["receipt_image"]))
            if strict_release or job.get("reviewer"):
                return await asyncio.to_thread(tms.submit, job, strict_release=True)
            return await asyncio.to_thread(tms.submit, job)
        except DriverError as exc:
            return {"state": "failed" if kind == "print" else "review", "reason": str(exc), "verified": False}
        except Exception:
            return {"state": "unknown", "reason": "未收到完整确认，请人工核实，未自动重试", "verified": False}

    try:
        if job["state"] == "verify":
            result = await invocations.call_read(
                operation="driver-verify", account_ids=(SETTLEMENT_ACCOUNT_ID,), handler=execute
            )
        else:
            recorded = await invocations.call_business(
                operation="driver-" + kind,
                request_id=str(request_id),
                actor_id=job.get("reviewer") or "driver:" + str(job["driver_id"]),
                source="console",
                arguments={"tracking_number": no, "task": str(job["id"])},
                write=True,
                handler=execute,
                verify=lambda response: response.get("verified") is True,
                account_ids=(SETTLEMENT_ACCOUNT_ID,),
                resource_keys=(("business", "driver-" + kind, SETTLEMENT_ACCOUNT_ID, no),),
            )
            result = recorded.get("result") or {}
        if not result.get("state"):
            raise ValueError("未确认")
    except Exception:
        result = {"state": "unknown", "reason": "结果不明，请人工核实，未自动重试"}
    await asyncio.to_thread(finish, db, kind, job, result)
    return result


def _save_signs(db, batch, statuses):
    # Keep cargo, claim and proof fields intact. Never undo a signature with a late response.
    changes = []
    for job in batch:
        no = job["tracking_number"]
        patch = {"sign_attempt_at": int(time.time()), "sign_error": no not in statuses}
        if no in statuses:
            # Only a fresh, complete main-route response can clear the previous fact.
            patch["abnormal_sign"] = None
            patch.update(statuses[no])
        changes.append((no, job["revision"], json.dumps(patch)))
    _merge_checks(db, changes)


def _merge_checks(db, changes):
    with db() as cur:
        cur.executemany(
            """INSERT INTO driver_tasks (tracking_number,revision,details) VALUES (%s,%s,%s)
            ON DUPLICATE KEY UPDATE details=IF(
                revision=VALUES(revision) AND proof_id IS NULL AND COALESCE(details->>'$.signed','false') <> 'true',
                JSON_MERGE_PATCH(COALESCE(details,JSON_OBJECT()),VALUES(details)),details)""",
            sorted(changes),
        )


def _sync_signs(db, jobs):
    # Bound each scheduler pass. Committed batches survive process restarts.
    pending = sorted(
        (j for j in jobs if j["sign_due"]),
        key=lambda j: (not j["sign_priority"], j["sign_attempt_at"]),
    )[:100]
    if not pending:
        return
    session = None
    try:
        for start in range(0, len(pending), tms.ROUTE_BATCH_SIZE):
            batch = pending[start:start + tms.ROUTE_BATCH_SIZE]
            if start:
                time.sleep(0.25)
            try:
                if session is None:
                    session = tms.session()[0]
                statuses = tms.sign_statuses(session, [j["tracking_number"] for j in batch])
            except Exception as exc:
                logging.warning("司机派送融辉签收查询失败，保留待核，原因类型 %s", type(exc).__name__)
                _save_signs(db, batch, {})
                break
            _save_signs(db, batch, statuses)
            if len(statuses) != len(batch):
                logging.warning("司机派送融辉主单轨迹缺失或不完整，%d 票待核", len(batch) - len(statuses))
                if not statuses:
                    break
    finally:
        if session is not None:
            session.close()


def _sync_problems(db, jobs):
    # A failed call clears that batch's details. Never publish a failed read as zero problems.
    due = sorted(
        (job for job in jobs if not job["outside_delivery"] and job["problem_attempt_at"] <= time.time() - 300),
        key=lambda job: job["problem_attempt_at"],
    )[: tms.ROUTE_BATCH_SIZE]
    if not due:
        return
    session = None
    try:
        session = tms.session()[0]
        records = tms.problem_lists(session, [job["tracking_number"] for job in due])
    except Exception as exc:
        logging.warning("司机派送问题件查询失败，原因类型 %s", type(exc).__name__)
        records = {}
    finally:
        if session is not None:
            session.close()
    changes = []
    for job in due:
        no = job["tracking_number"]
        patch = {"problem_attempt_at": int(time.time()), "problems": records.get(no)}
        changes.append((no, job["revision"], json.dumps(patch)))
    _merge_checks(db, changes)


def enrich(db):
    with db() as cur:
        cur.execute("""SELECT 1 FROM driver_devices d JOIN finance_delivery_drivers f ON d.driver_id=f.id
            WHERE f.status='active' AND d.device_hash IS NOT NULL AND d.valid_until>UTC_TIMESTAMP() LIMIT 1""")
        bound = bool(cur.fetchone())
        jobs = rows(cur, for_refresh=True)
    # The office needs collection amounts even when no driver is logged in.
    cards = [job for job in jobs if job["detail_due"]][:3]
    for job in cards:
        no = job["tracking_number"]
        try:
            with closing(tms.session()[0]) as session:
                facts = tms.query(session, no)
            # Successful details already include this waybill's main route.
            facts["sign_attempt_at"] = int(time.time())
            job["sign_due"] = False
        except tms.OutsideDeliveryScope as change:
            facts = {"outside_delivery": {"destination": change.destination, "method": change.method}}
        except Exception:
            facts = {"error": "融辉详情待核"}
        with db() as cur:
            # A driver may have claimed or released the order during the platform request.
            task = lock_task(cur, no)
            prior = json.loads(task["details"] or "{}")
            if task["revision"] != job["revision"] or task["proof_id"] or prior.get("signed"):
                continue
            # A failed read cannot undo a confirmed change or supply old amounts.
            preserve = ("problem_attempt_at", "problems")
            if facts.get("error"):
                facts["detail_failures"] = min(3, detail_failures(prior) + 1)
                preserve += ("outside_delivery",)
            if facts.get("error") or facts.get("outside_delivery"):
                preserve += ("sign_attempt_at", "sign_error", "signed", "signed_day", "abnormal_sign")
            for key in preserve:
                if key in prior:
                    facts[key] = prior[key]
            job["outside_delivery"] = bool(facts.get("outside_delivery"))
            cur.execute(
                """UPDATE driver_tasks SET details=%s,checked_at=UTC_TIMESTAMP() WHERE tracking_number=%s
                       AND revision=%s AND proof_id IS NULL""",
                (json.dumps(facts), no, job["revision"]),
            )
    _sync_signs(db, jobs)
    if bound:
        _sync_problems(db, jobs)


def wake_print(scheduler, held):
    """Advance only the normal, single-instance job. A notification never carries work."""
    from apscheduler.schedulers.base import STATE_RUNNING

    if held or scheduler is None or scheduler.state != STATE_RUNNING:
        return False
    job = scheduler.get_job("driver.print")
    if job is None or job.next_run_time is None:
        return False
    now = dt.datetime.now(dt.timezone.utc)
    if job.next_run_time > now:
        job.modify(next_run_time=now)
    return True


def install(scheduler, factory, invocations, finance, arrivals_reader, hold, *, poll_factory):
    db = partial(transaction, factory)
    # Keep the lifecycle-owned factory, not a borrowed session or a slot's inner pool.
    # Each reserve/finish transaction releases its connection before any external work.
    poll_db = partial(transaction, poll_factory)

    @scheduled("driver_problem")
    async def report():
        if not hold():
            await process_report(db, factory, invocations)

    async def process(kind):
        for _ in range(10):
            if hold() or not await run_once(poll_db, invocations, kind):
                break

    @scheduled("driver_details")
    async def details():
        if not hold():
            # Run even if the TMS session is unavailable. Each pass takes a bounded set of task locks.
            await asyncio.to_thread(settle_day, db)
        if not hold():
            await invocations.call_read(
                operation="driver-details",
                account_ids=(SETTLEMENT_ACCOUNT_ID,),
                handler=lambda: asyncio.to_thread(enrich, db),
            )

    @scheduled("driver_prices")
    async def prices():
        if not hold():
            await calculate(db, finance, arrivals_reader, invocations)

    def locate():
        with activity("driver_location") as accepted:
            if not accepted or hold():
                return
            from shared.driver_maps import locate_pending

            locate_pending(db, rows)

    for name, seconds, handler, args in [
        ("print", 3, process, ["print"]),
        ("sign", 8, process, ["sign"]),
        ("detail", 15, details, []),
        ("problem", 8, report, []),
        ("prices", 60, prices, []),
        ("maps", 45, locate, []),
    ]:
        scheduler.add_job(
            handler,
            "interval",
            seconds=seconds,
            id="driver." + name,
            args=args,
            max_instances=1,
            coalesce=True,
            replace_existing=True,
            misfire_grace_time=seconds,
        )


def suggestions(factory, codes):
    if not codes:
        return {}
    with transaction(factory) as cur:
        marks = ",".join(["%s"] * len(codes))
        cur.execute(
            """SELECT t.tracking_number,f.id,f.name FROM driver_tasks t
            JOIN driver_proofs p ON t.proof_id=p.id AND t.driver_id=p.driver_id
            JOIN finance_delivery_drivers f ON f.id=t.driver_id AND f.status='active'
            WHERE t.tracking_number IN ("""
            + marks
            + ")",
            tuple(codes),
        )
        return {r["tracking_number"]: {"id": r["id"], "name": r["name"]} for r in cur.fetchall()}
