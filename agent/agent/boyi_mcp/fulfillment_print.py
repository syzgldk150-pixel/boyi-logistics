"""Claim exactly one already requested driver signature copy, never a reprint."""
from __future__ import annotations

from decimal import Decimal
from time import monotonic

from agent import driver_printer_settings, driver_worker
from agent.boyi_mcp import printing
from agent.release_activity import scheduled
from agent.tms_runtime import driver_delivery as office
from agent.tms_runtime import platform_waybill_print as labels
from agent.tms_runtime.direct_execution import call_blocking
from shared.async_work import drain_thread
from shared.automation_project_authorization import canonical_sha256
from shared.driver_dispatch import DriverError, check, complete, current, event, numeric_text
from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID

_JOB = """SELECT j.id,j.request_id,j.tracking_number,j.driver_id,j.revision,j.reprint,j.state,t.print_state
    FROM driver_print_jobs j JOIN driver_tasks t ON t.tracking_number=j.tracking_number
    AND t.revision=j.revision AND t.driver_id=j.driver_id
    WHERE j.tracking_number=%s AND j.state<>'cancelled' ORDER BY j.id DESC LIMIT 2"""
STATES = frozenset({"waiting", "sending", "queued", "failed", "unknown"})


def _job(cur, number, *, lock=False):
    cur.execute(_JOB + (" FOR UPDATE OF j SKIP LOCKED" if lock else ""), (number,))
    rows = cur.fetchall()
    if not rows:
        return None
    job = rows[0]
    check(job["tracking_number"] == number and job["state"] in STATES and job["state"] == job["print_state"])
    if job["state"] == "waiting" and not job["reprint"]:
        check(len(rows) == 1)
        cur.execute("""SELECT id FROM driver_print_jobs WHERE tracking_number=%s
                       AND id<>%s AND state<>'cancelled' LIMIT 1""", (number, job["id"]))
        check(not cur.fetchone())
    return job


def _reference(job, revision):
    return canonical_sha256([job[k] for k in ("id", "request_id", "tracking_number", "driver_id", "revision")]
                            + [revision])


def inspect(db, number):
    with db() as cur:
        job = _job(cur, number)
    if not job:
        return {"status": "no_linked_job", "executed": False, "retry_allowed": False}
    result = {"status": "read", "executed": False, "print_state": job["state"], "reprint": bool(job["reprint"]),
              "paper_confirmed": None, "retry_allowed": False}
    if job["state"] == "waiting" and not job["reprint"]:
        device = driver_printer_settings.read_settings()
        if device["source"] == "saved":
            result["print_ref"] = _reference(job, device["revision"])
    return result


def _zero(*values):
    for value in values:
        amount = numeric_text(value)
        check(amount is not None and Decimal(amount).is_zero())


def _check_row(row, number, state):
    check(row["no"] == number and row["print"] == state and not row["detailError"] and not row["handover"] and not row["proof"]
          and not row["issue"] and not row["later"] and not row["partialClaim"] and not row["retakeReason"]
          and type(row["total"]) is int and type(row["arrived"]) is int and complete(row))
    _zero(row["pay"], row["cod"])


def _claim(db, number, reference, actor):
    device = driver_printer_settings.read_settings()
    check(device["source"] == "saved")
    with db() as cur:
        job = _job(cur, number, lock=True)
        check(job and job["state"] == "waiting" and not job["reprint"]
              and _reference(job, device["revision"]) == reference)
        row = driver_worker.check_job(cur, job, printing=True)
        _check_row(row, number, "waiting")
        cur.execute("UPDATE driver_print_jobs SET state='sending' WHERE id=%s AND state='waiting' AND reprint=0",
                    (job["id"],))
        check(cur.rowcount == 1)
        cur.execute("""UPDATE driver_tasks SET print_state='sending' WHERE tracking_number=%s AND driver_id=%s
                       AND revision=%s AND print_state='waiting'""", (number, job["driver_id"], job["revision"]))
        check(cur.rowcount == 1)
        event(cur, "mcp:" + actor, "mcp_driver_print_request", number, driver=job["driver_id"], revision=job["revision"])
    return job, device


def _send(db, job, device, deadline):
    number = job["tracking_number"]
    try:
        check(monotonic() < deadline)
        session, profile = office.session()
        facts = office.query(session, number, strict_release=True)
        check(facts["signed"] is False and not facts.get("abnormal_sign") and facts["hold"] is False
              and type(facts["quantity"]) in (str, int) and str(facts["quantity"]) == str(job["total"]))
        _zero(facts["pay"], facts["collect"])
        page = labels._ronghui_print_page(session, 10)
        label = labels._ronghui_row(session, page, number, 10)
        check(type(label["PRINT_NUM"]) is int and label["PRINT_NUM"] == 0)
        _zero(label["TOPAYMENT"], label["GOODS_PAYMENT"], label["INSURANCE"])
        with db() as cur:
            existing = _job(cur, number)
            check(existing and existing["id"] == job["id"] and existing["state"] == "sending")
            row = current(cur, number, job["revision"], job["driver_id"])
            _check_row(row, number, "sending")
            check(row["total"] == job["total"])
        calls = office.delivery_calls(page["html"], label, number)
    except Exception:
        return printing._blocked()

    return printing.queue_first_copy(profile, number, device, deadline, calls,
                                     driver_job=driver_worker.invocation_id("print", job).hex)


@scheduled("driver_job")
async def _process(db, invocations, number, reference, actor):
    try:
        job, device = await drain_thread(_claim, db, number, reference, actor)
    except DriverError:
        previous = await drain_thread(inspect, db, number)
        if previous.get("print_state") in ("unknown", "sending"):
            return printing._uncertain()
        return printing._blocked()

    account = SETTLEMENT_ACCOUNT_ID
    deadline = monotonic() + 45

    async def send():
        return await call_blocking(_send, db, job, device, deadline, timeout_sec=80)

    try:
        record = await invocations.call_business(
            operation="mcp-ronghui-driver-signature-copy", source="mcp", actor_id="mcp:station-label-printer",
            request_id=canonical_sha256(["ronghui", "driver-signature-copy", number]),
            arguments={"waybill_no": number, "task": str(job["id"]), "requested_by": actor,
                       "printer_revision": device["revision"]}, account_ids=(account,),
            resource_keys=(("business", "driver-printer", "station", "admin"),
                           ("business", "driver-print", account, number),
                           ("business", "platform-waybill-print-log", account, number)),
            handler=send, write=True, verify=lambda result: result == printing._verified(),
        )
        result = record.get("result")
        if record.get("status") == "COMPLETED" and result == printing._verified():
            state, message = "queued", ""
        elif result == printing._blocked():
            state, message = "failed", "未通过门店首打核验，未打印"
        else:
            state, message = "unknown", "需核实打印队列与原站记录，禁止重打"
    except Exception:
        state, message = "unknown", "结果不明，请核实打印记录，禁止重打"
    await drain_thread(driver_worker.finish, db, "print", job, {"state": state, "reason": message})

    def read_back():
        with db() as cur:
            saved = _job(cur, number)
        check(saved and saved["id"] == job["id"] and saved["state"] == state)

    await drain_thread(read_back)
    return {"queued": printing._verified, "failed": printing._blocked, "unknown": printing._uncertain}[state]()


async def process(db, invocations, number, reference, actor):
    try:
        return await _process(db, invocations, number, reference, actor) or printing._blocked()
    except Exception:
        return printing._uncertain()
