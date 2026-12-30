"""Single-ticket, read-only warehouse lookups. Only Console can issue the lookup permit."""

import datetime as dt
import re
from contextlib import closing

from agent.driver_worker import transaction
from agent.tms_runtime import driver_delivery as tms
from agent.tms_runtime.scripts import ronghui_tms_tracking as tracking
from shared.async_work import drain_thread
from shared.driver_dispatch import DriverError, STATION, ZONE, check, digest, scan_main
from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID

ARRIVAL_SITES = frozenset({"邵阳操作场", STATION})


def _consume(factory, body):
    check(isinstance(body, dict) and set(body) == {"permit"} and isinstance(body["permit"], str)
          and re.fullmatch("[0-9a-f]{64}", body["permit"]), "查货请求无效")
    key = digest(body["permit"])
    with transaction(factory) as cur:
        cur.execute("""SELECT scan_code,driver_id,report_id FROM driver_scan_requests
                       WHERE request_hash=%s AND expires_at>UTC_TIMESTAMP() FOR UPDATE""", (key,))
        row = cur.fetchone()
        check(row, "查货请求已失效，请重新扫码")
        no = scan_main(row["scan_code"])
        if row["driver_id"] and not row["report_id"]:
            cur.execute("""SELECT 1 FROM driver_devices d JOIN finance_delivery_drivers f ON f.id=d.driver_id
                           WHERE d.driver_id=%s AND d.device_hash IS NOT NULL AND d.valid_until>UTC_TIMESTAMP()
                           AND f.status='active'""", (row["driver_id"],))
        else:
            check(not row["driver_id"] and row["report_id"], "查货请求无效")
            cur.execute("""SELECT 1 FROM driver_scan_claims WHERE id=%s AND tracking_number=%s
                           AND confirmed_at IS NOT NULL AND closed_at IS NULL""", (row["report_id"], no))
        check(cur.fetchone(), "司机或上报状态已变化，请刷新")
        cur.execute("DELETE FROM driver_scan_requests WHERE request_hash=%s", (key,))
    return no, bool(row["report_id"]), row["scan_code"]


def warehouse_arrival(no, total, raw, code=None):
    """The last hub in a generic track can be a different city. Count only our two unloading sites."""
    check(all(isinstance(r, dict) and isinstance(r.get("BILL_CODE"), str) and r["BILL_CODE"].strip() for r in raw),
          "融辉扫描记录缺少单号，请办公室核实")
    children = tracking._normalize_child_rows(raw)
    for item in children:
        bill = item["child_waybill_no"]
        if bill == no or bill.startswith("H"):
            continue
        check(scan_main(bill) == no, "融辉扫描记录与主单不符，请办公室核实")
        try:
            moment = dt.datetime.fromisoformat(item["scan_time"].replace("Z", "+00:00"))
            if moment.tzinfo:
                moment = moment.astimezone(ZONE).replace(tzinfo=None)
            item["scan_time"] = moment.isoformat()
        except ValueError:
            raise DriverError("融辉子单扫描时间异常，请办公室核实") from None
    latest = tracking.latest_child_facts(no, children)
    check(latest is not None, "融辉子单记录不完整或相互冲突，请办公室核实")
    check(len(latest) <= total, "子单数量超过开单件数，请办公室核实")
    # Unloading can precede the first recorded scan. Only a full set disproves a missing child.
    if code and code != no and len(latest) == total:
        check(code in latest, "子单号与融辉整票记录不符，请核对条码")
    if not latest:
        return None
    return sum(1 for r in latest.values()
               if r["scan_station"] in ARRIVAL_SITES and r["scan_type"] in tracking.ARRIVAL_SCAN_TYPES)


def read_ticket(no, office, code=None):
    with closing(tms.session()[0]) as session:
        url = tracking._resolve_widget_menu_url(session, timeout=6)
        facts = tms.query(session, no, tracking_url=url)
        if not office:
            check(not facts["signed"], "这票已经签收")
            check(not facts.get("abnormal_sign"), "融辉已有异常签收，请办公室核实")
            check(not facts["hold"], "这票尚未放货，请联系办公室")
        value = facts["quantity"]
        check(type(value) in (str, int) and re.fullmatch("[1-9][0-9]{0,8}", str(value)), "开单件数待核，请联系办公室")
        total = int(value)
        raw = tracking._post_form_rows(session, tracking.SCAN_ROWS_URL, {"BILL_CODE": no}, tracking_url=url, strict=True)
        arrived = warehouse_arrival(no, total, raw, code)
        result = dict(no=no, total=total, arrived=arrived, checkedAt=dt.datetime.now(ZONE).isoformat(timespec="seconds"))
        if not office:
            result["facts"] = facts
        return result


async def lookup(factory, invocations, body):
    no, office, code = await drain_thread(_consume, factory, body)

    async def read():
        try:
            return await drain_thread(read_ticket, no, office, code)
        except DriverError:
            raise
        except Exception:
            raise DriverError("融辉实时查货失败，请稍后重试或联系办公室") from None

    return await invocations.call_read(operation="driver-scan-lookup", account_ids=(SETTLEMENT_ACCOUNT_ID,), handler=read)
