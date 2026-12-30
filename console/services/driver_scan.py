"""Online scan decisions. A scan never changes arrival statistics or publishes a TMS scan."""

import datetime as dt
import json
import re
import secrets

from shared.driver_dispatch import (
    BUSY, STATION, ZONE, DriverError, assign, check, complete, dial_numbers, digest, driver_cod,
    event, lock_task, numeric_text, past_assignment, scan_main,
)
from shared.driver_publication import load_publication

ACTIONS = {"scan-lookup", "scan-claim"}
RECHECK = "arrival-recheck"
CLOSE = "arrival-close"


def needs_read(op, data):
    return op in ACTIONS or (op == "contact" and isinstance(data, dict) and "scanCode" in data and "opened" not in data)


def _report(cur, data, *, locked=False):
    check(isinstance(data, dict) and type(data.get("id")) is int and data["id"] > 0, "请核对到货上报")
    cur.execute("""SELECT * FROM driver_scan_claims WHERE id=%s AND confirmed_at IS NOT NULL
                   AND closed_at IS NULL""" + (" FOR UPDATE" if locked else ""), (data["id"],))
    report = cur.fetchone()
    check(report and report["tracking_number"] == data.get("no"), "该上报已处理或状态变化，请刷新")
    return report


def _local_guard(cur, no, driver, *, lock=False):
    """Run before an upstream read and again before revealing data or changing custody."""
    if lock:
        task = lock_task(cur, no)
    else:
        cur.execute("SELECT * FROM driver_tasks WHERE tracking_number=%s", (no,))
        task = cur.fetchone()
    today = dt.datetime.now(ZONE).date()
    if task:
        check(not task["driver_id"] or task["driver_id"] == driver, "这票已被其他司机接单")
        check(not task["proof_id"] and not task["signed_day"], "这票已签收或已提交签收照片")
        check(not past_assignment(task, today) and not task["handover"], "该票已跨天交接，请联系办公室")
        check(task["delivery_progress"] not in ("later", "pending"), "本票已标记送达，请同步清单")
        details = json.loads(task["details"] or "{}")
        check(not details.get("signed"), "这票已经签收")
        check(not details.get("abnormal_sign"), "融辉已有异常签收，请办公室核实")
        check(not details.get("outside_delivery"), "这票已转自提或改派其他网点")
    suffix = " FOR SHARE" if lock else ""
    cur.execute("""SELECT tms_signed,r13_sign_at,r13_current,delivery_method,first_arrival_date,last_seen_r13_at
                   FROM daily_sign_ledger WHERE tracking_number=%s""" + suffix, (no,))
    ledger = cur.fetchone() or {}
    check(not ledger.get("tms_signed") and not ledger.get("r13_sign_at"), "这票已经签收")
    check(not (ledger.get("r13_current") and ledger.get("delivery_method") == "自提"), "自提单不能派送")
    seen = ledger.get("last_seen_r13_at")
    if seen and not ledger["r13_current"]:
        check(seen.date() < today and not (task and task["driver_id"] and not task["scan_claim_id"]),
              "派送范围已变化，请办公室核实")
    cur.execute("""SELECT 1 FROM waybill_sign_events WHERE tracking_number=%s AND is_main_waybill=1
                   AND scan_type='签收' AND scanned_at>=COALESCE(%s,'1000-01-01') LIMIT 1""" + suffix,
                (no, ledger.get("first_arrival_date")))
    check(not cur.fetchone(), "这票已经签收")
    cur.execute("""SELECT a.delivery_method,a.destination_station FROM arrival_stat_items a
                   JOIN arrival_stat_runs r ON r.run_id=a.run_id WHERE a.tracking_number=%s
                   AND r.is_active=1 AND r.status='success' AND r.business_date<=%s
                   ORDER BY r.business_date DESC,r.id DESC LIMIT 1""" + suffix, (no, today))
    station = cur.fetchone()
    check(not station or (station["delivery_method"] == "派送" and station["destination_station"] == STATION),
          "到货记录为自提或其他网点，请办公室核实")
    return task


def prepare(cur, op, data, driver=None):
    check(isinstance(data, dict), "扫码请求格式无效")
    permit = secrets.token_hex(32)
    request_hash = digest(permit)
    if op == RECHECK:
        report = _report(cur, data, locked=True)
        no, report_id = report["tracking_number"], report["id"]
        code = no
        # Only the newest attempt may clear this marker. A failed read cannot revive an older approval.
        cur.execute("UPDATE driver_scan_claims SET recheck_request=%s WHERE id=%s", (request_hash, report_id))
    else:
        code = data.get("scanCode")
        no, report_id = scan_main(code), None
        check(driver and (op == "scan-lookup" or data.get("no") == no), "扫码单号不一致")
        check(op != "contact" or (data.get("poolDial") is True and data.get("target") == "recipient"
                                  and data.get("kind") == "dial"), "仅能联系收货人")
        task = _local_guard(cur, no, driver)
        if code == no and not (task and task["driver_id"] == driver):
            # A main number alone must not expand the published pool.
            publication = load_publication(cur, dt.datetime.now(ZONE))
            from shared.driver_dispatch import rows
            check(any(r["no"] == no and not r["owner"] for r in rows(cur, driver, numbers=[no], publication=publication)),
                  "请扫描货物上的子单条码")
    cur.execute("DELETE FROM driver_scan_requests WHERE expires_at<=UTC_TIMESTAMP() LIMIT 50")
    cur.execute("""INSERT INTO driver_scan_requests(request_hash,scan_code,driver_id,report_id,expires_at)
                   VALUES(%s,%s,%s,%s,UTC_TIMESTAMP()+INTERVAL 30 SECOND)""", (request_hash, code, driver, report_id))
    return permit, no


def read(app, permit, no):
    response = app._agent_request("POST", "/internal/v1/driver/scan-lookup", payload={"permit": permit}, timeout=35)
    check(isinstance(response, dict), "实时查货响应异常，请稍后刷新")
    if response.get("ok") is not True:
        if response.get("error_code") == "DRIVER_SCAN" and isinstance(response.get("error"), str):
            raise DriverError(response["error"])
        raise DriverError("实时查货失败，请检查网络或联系办公室核对融辉登录状态")
    live = response.get("data")
    check(isinstance(live, dict) and live.get("no") == no and type(live.get("total")) is int
          and live["total"] > 0 and "arrived" in live and (live["arrived"] is None or
          (type(live["arrived"]) is int and 0 <= live["arrived"] <= live["total"])), "查货结果不完整，请重新扫码")
    try:
        checked = dt.datetime.fromisoformat(live["checkedAt"])
        check(checked.tzinfo and -5 <= (dt.datetime.now(ZONE) - checked).total_seconds() < 60, "查询已过期，请刷新到货")
    except (ValueError, TypeError, KeyError):
        raise DriverError("查货时间异常，请刷新到货") from None
    return live


def decision(cur, driver, op, data, live):
    code = data.get("scanCode")
    no = scan_main(code)
    check(live and live["no"] == no, "查货单号不匹配")
    facts = live.get("facts")
    check(isinstance(facts, dict) and facts.get("signed") is False and facts.get("hold") is False
          and not facts.get("abnormal_sign") and not facts.get("outside_delivery") and not facts.get("error")
          and str(facts.get("quantity")) == str(live["total"]), "派送状态变化，请重新扫码")
    writing = op != "scan-lookup"
    now = dt.datetime.now(ZONE)
    publication = load_publication(cur, now, locking=writing)
    sheet = publication[1].get(no)
    check(not sheet or sheet["signClass"] in ("due", "exempt", "future"), "该票不在可派送范围")
    task = _local_guard(cur, no, driver, lock=writing)
    mine = bool(task and task["driver_id"])
    version = task["revision"] if task else 1
    if mine:
        check(not task["issue"], "该票有派送异常，请先核实")
    if code == no and not mine:
        check(sheet, "请扫描货物上的子单条码")
    phones = dial_numbers(facts.get("phone"))
    phone = phones[0] if len(phones) == 1 and len(phones[0]) >= 8 else ""
    row = dict(no=no, version=version, scanCode=code, owner="me" if mine else "", total=live["total"],
               arrived=live["arrived"], address=facts.get("address") or "地址待核", goods=facts.get("goods") or "",
               recipient=facts.get("recipient") or "", weight=numeric_text(facts.get("weight")),
               pay=numeric_text(facts.get("pay")), cod=driver_cod(facts), method="派送", receipt=facts.get("receipt"),
               phoneHint="尾号 " + phone[-4:] if phone else "", signClass=sheet["signClass"] if sheet else "",
               r13=bool(sheet), proof=False, signed=False, print=task["print_state"] if task else "")
    stamp = digest(json.dumps([driver, row, str(now.date())], ensure_ascii=False, sort_keys=True))
    row.update(scanStamp=stamp, checkedAt=live["checkedAt"])
    if not writing:
        return row
    check(data.get("no") == no and type(data.get("version")) is int and data["version"] == version
          and data.get("scanStamp") == stamp, "运单信息或到货件数已变化，请刷新到货后重新确认")
    if op == "contact":
        check(not mine and phone, "已接单或电话待核，请同步清单")
        return dict(row, phone=phone, driverId=None)
    mode = data.get("mode")
    check(mode in ("claim", "wait", "confirm"), "请确认接单方式")
    check(mode == "claim" if complete(row) else mode in ("wait", "confirm"), "请核对现场件数后重新操作")
    check(not mine or mode != "wait", "这票已经接单")
    check(row["print"] not in BUSY, "正在打印，请稍后再操作")
    if mode == "confirm":
        check(type(data.get("confirmedTotal")) is int and data["confirmedTotal"] == row["total"],
              "请确认已找到全部货物")
    _save_claim(cur, driver, task, row, facts, mode, now, bool(sheet))
    return row


def _save_claim(cur, driver, task, row, facts, mode, now, listed):
    no = row["no"]
    actor = f"driver:{driver}"
    stamp = now.replace(tzinfo=None)
    confirmation = stamp if mode == "confirm" else None
    version = row["version"]
    if not task["driver_id"]:
        assign(cur, dict(row, dispatchable=True), driver)
        version += 1
        event(cur, actor, "claim", no, "仓库扫码接单", driver=driver, revision=version)
    else:
        check(not task["proof_id"] and not task["handover"], "这票已交接，请同步清单")
        cur.execute("""SELECT 1 FROM driver_events WHERE tracking_number=%s AND task_driver_id=%s AND task_revision=%s
                       AND action='retake' LIMIT 1 FOR SHARE""", (no, driver, version))
        check(not cur.fetchone(), "该票需重拍，请在送货页处理")
    if task["scan_claim_id"]:
        claim_id = task["scan_claim_id"]
        cur.execute("""UPDATE driver_scan_claims SET scanned_code=%s,arrived=%s,observed_at=%s,confirmed_at=%s,
                       listed_at_claim=listed_at_claim OR %s
                       WHERE id=%s AND tracking_number=%s AND driver_id=%s AND revision=%s AND expected=%s
                       AND confirmed_at IS NULL AND closed_at IS NULL AND (arrived IS NULL OR arrived<expected)""",
                    (row["scanCode"], row["arrived"], stamp, confirmation, listed, claim_id, no, driver, version, row["total"]))
        check(cur.rowcount == 1, "接单状态或件数已变化，请同步清单")
    else:
        cur.execute("""INSERT INTO driver_scan_claims(tracking_number,scanned_code,driver_id,revision,expected,
                       arrived,observed_at,confirmed_at,listed_at_claim) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (no, row["scanCode"], driver, version, row["total"], row["arrived"], stamp, confirmation, listed))
        claim_id = cur.lastrowid
    previous = json.loads(task["details"] or "{}")
    details = {**{k: previous[k] for k in ("problems", "problem_attempt_at") if k in previous},
               **facts, "sign_attempt_at": int(now.timestamp())}
    cur.execute("""UPDATE driver_tasks SET scan_claim_id=%s, details=%s, checked_at=UTC_TIMESTAMP(),
                   partial_claim=partial_claim OR %s WHERE tracking_number=%s AND revision=%s AND driver_id=%s""",
                (claim_id, json.dumps(details, ensure_ascii=False), bool(confirmation), no, version, driver))
    if confirmation:
        before = "无数据" if row["arrived"] is None else str(row["arrived"]) + " 件"
        event(cur, actor, "arrival_report", no, f"实物点齐 {row['total']} 件，融辉 {before}，条码 {row['scanCode']}",
              driver=driver, revision=version)


def pending_reports(cur):
    cur.execute("""SELECT s.id,s.tracking_number no,s.scanned_code code,s.expected total,s.arrived,
                   s.driver_id driverId,f.name,s.confirmed_at reportedAt,s.rechecked_arrived recheckedArrived,
                   s.rechecked_total recheckedTotal,IF(s.recheck_request IS NULL,s.rechecked_at,NULL) recheckedAt,s.revision,
                   t.scan_claim_id=s.id active
                   FROM driver_scan_claims s
                   LEFT JOIN finance_delivery_drivers f ON f.id=s.driver_id
                   LEFT JOIN driver_tasks t ON t.tracking_number=s.tracking_number
                   WHERE s.confirmed_at IS NOT NULL AND s.closed_at IS NULL ORDER BY s.confirmed_at,s.id""")
    reports = cur.fetchall()
    for r in reports:
        for key in ("reportedAt", "recheckedAt"):
            r[key] = str(r[key])[:19] if r[key] else ""
        r["active"] = bool(r["active"])
    return list(reports)


def office(cur, actor, op, data, live=None, *, permit=None):
    report = _report(cur, data, locked=True)
    no = report["tracking_number"]
    now = dt.datetime.now(ZONE).replace(tzinfo=None)
    if op == RECHECK:
        check(live and live["no"] == no, "运单已变化，请刷新")
        check(permit and report["recheck_request"] == digest(permit), "另有更新的查询，请刷新后核对")
        cur.execute("""UPDATE driver_scan_claims SET recheck_request=NULL,rechecked_at=%s,rechecked_arrived=%s,rechecked_total=%s
                       WHERE id=%s""", (now, live["arrived"], live["total"], report["id"]))
        return {"arrived": live["arrived"], "total": live["total"], "checkedAt": str(now)[:19]}
    check(op == CLOSE and not report["recheck_request"] and report["rechecked_at"]
          and report["expected"] == report["rechecked_total"]
          and report["rechecked_arrived"] == report["expected"], "请先重新查询，核实融辉到货件数与开单件数一致")
    note = data.get("note", "")
    check(isinstance(note, str) and len(note.strip()) <= 100 and not re.search(r"[\x00-\x1f]", note), "处理备注限 100 字")
    cur.execute("UPDATE driver_scan_claims SET closed_at=%s,closed_by=%s,note=%s WHERE id=%s",
                (now, actor, note.strip(), report["id"]))
    event(cur, actor, "arrival_close", no, "已核实到货 " + str(report["expected"]) + " 件 " + note.strip(),
          driver=report["driver_id"], revision=report["revision"])
    return {"closed": True}
