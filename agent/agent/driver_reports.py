"""Only a driver's explicit submission can initiate a Ronghui delivery problem report."""

import asyncio
import uuid

from pymysql.cursors import DictCursor

from agent.tms_runtime import driver_problem
from shared.driver_dispatch import PROBLEM_TYPES, DriverError, check, current, event
from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID
from shared.problem_write_intents import ProblemWriteIntents


def _reserve(db):
    with db() as cur:
        cur.execute("""UPDATE driver_problem_reports SET state='unknown',reason='处理超时，请回查融辉'
            WHERE state='sending' AND updated_at<NOW()-INTERVAL 10 MINUTE""")
        cur.execute("""SELECT event_id FROM driver_problem_reports WHERE state IN ('ready','verify')
            ORDER BY updated_at,event_id LIMIT 1 FOR UPDATE SKIP LOCKED""")
        candidate = cur.fetchone()
        if not candidate:
            return None
        cur.execute("""SELECT p.event_id id,p.problem_type,p.description,p.operator,p.state,p.owner_type,
            p.driver_confirmed,p.attempt,p.guid,i.jpeg,e.detail,e.tracking_number,
            e.task_driver_id driver_id,e.task_revision revision
            FROM driver_problem_reports p JOIN driver_events e ON p.event_id=e.id
            JOIN driver_event_images i ON p.event_id=i.event_id
            WHERE e.action='contact' AND p.event_id=%s""", (candidate["event_id"],))
        job = cur.fetchone()
        if not job:
            cur.execute("""UPDATE driver_problem_reports SET state='review',reason='缺少联系记录或截图'
                WHERE event_id=%s""", (candidate["event_id"],))
            return None
        if job["state"] == "ready":
            try:
                check(job["driver_confirmed"] and not job["guid"] and job["jpeg"], "缺少司机确认或截图")
                check(PROBLEM_TYPES.get(job["detail"]) == job["problem_type"], "问题类型已变化")
                no = job["tracking_number"]
                row = current(cur, no, job["revision"], job["driver_id"])
                check(not row["proof"] and row["issue"] == job["detail"], "已恢复派送或交付状态变化")
                # A different description or a reassignment cannot bypass a prior uncertain write.
                cur.execute("""SELECT p.event_id FROM driver_problem_reports p
                    JOIN driver_events e ON p.event_id=e.id
                    WHERE e.tracking_number=%s AND p.problem_type=%s
                    AND p.state IN ('unknown','verify','sending') LIMIT 1 FOR UPDATE""", (no, job["problem_type"]))
                check(not cur.fetchone(), "本票存在同类问题件未核实，请先回查原记录")
                cur.execute("SELECT id FROM finance_delivery_drivers WHERE id=%s AND status='active'",
                            (job["driver_id"],))
                check(cur.fetchone(), "司机账号已停用")
                cur.execute("""SELECT id FROM driver_events WHERE tracking_number=%s AND task_driver_id=%s
                    AND task_revision=%s AND action IN ('contact','issue','resolve') ORDER BY id DESC LIMIT 1""",
                            (no, job["driver_id"], job["revision"]))
                latest = cur.fetchone()
                check(latest and latest["id"] == job["id"], "联系记录已更新，未上传旧截图")
            except DriverError as exc:
                cur.execute("UPDATE driver_problem_reports SET state='review',reason=%s WHERE event_id=%s",
                            (str(exc)[:200], job["id"]))
                return None
        cur.execute("UPDATE driver_problem_reports SET state='sending' WHERE event_id=%s", (job["id"],))
        return job


def _finish(db, job, result):
    state = result.get("state")
    if state == "verified" and (result.get("verified") is not True or not result.get("guid")):
        state = "unknown"
    if state not in ("failed", "verified", "unknown") or (job["state"] == "verify" and state == "failed"):
        state = "unknown"
    reason = str(result.get("reason") or "未收到完整结果，请回查融辉")[:200]
    with db() as cur:
        cur.execute("""UPDATE driver_problem_reports SET state=%s,reason=%s,guid=%s
            WHERE event_id=%s AND state='sending' AND attempt=%s""",
                    (state, reason, result.get("guid") or job["guid"], job["id"], job["attempt"]))
        if not cur.rowcount:
            return
        if state == "verified":
            # Permit the normal independent tracking refresh to fetch the new record immediately.
            cur.execute("""UPDATE driver_tasks SET details=JSON_REMOVE(COALESCE(details,JSON_OBJECT()),
                '$.problem_attempt_at','$.problems') WHERE tracking_number=%s""", (job["tracking_number"],))
        event(cur, job["operator"], "problem_result", job["tracking_number"], reason,
              driver=job["driver_id"], revision=job["revision"])


async def process_report(db, factory, invocations):
    job = await asyncio.to_thread(_reserve, db)
    if not job:
        return False
    account = (SETTLEMENT_ACCOUNT_ID,)
    no = job["tracking_number"]
    try:
        if job["state"] == "verify":
            result = await invocations.call_read(operation="driver-problem-verify", account_ids=account,
                                                 handler=lambda: asyncio.to_thread(driver_problem.verify, job))
        else:
            intents = ProblemWriteIntents(factory, cursor_factory=DictCursor)
            request = str(uuid.uuid5(uuid.NAMESPACE_URL, f"driver/problem/{job['id']}/{job['attempt']}"))
            response = await invocations.call_business(
                operation="driver-problem", request_id=request, actor_id=job["operator"], source="console",
                arguments={"tracking_number": no, "event": job["id"]}, write=True,
                handler=lambda: asyncio.to_thread(driver_problem.publish, job, intents),
                verify=lambda r: r.get("verified") is True, account_ids=account,
                resource_keys=(("business", "driver-problem", SETTLEMENT_ACCOUNT_ID, no),),
            )
            result = response.get("result")
            if (not result and response.get("status") == "FAILED" and not response.get("started_at")
                    and response.get("error_code") in {"EXECUTION_RESOURCE_BUSY", "PLUGIN_RELEASE_HELD"}):
                result = {"state": "failed", "reason": "服务忙或更新中，本次未执行，请稍后重试"}
        if not isinstance(result, dict):
            raise ValueError("未收到结果")
    except Exception:
        result = {"state": "unknown", "reason": "未确认提交结果，只能回查融辉"}
    await asyncio.to_thread(_finish, db, job, result)
    return True
