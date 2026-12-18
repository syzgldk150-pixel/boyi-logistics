"""司机设备按本人读月账。申请、异议只写事实，不接受司机指定的收款人或应付款。"""

from __future__ import annotations

import calendar
import datetime as dt
import re
from decimal import Decimal

from shared.driver_account import money, statement
from shared.driver_dispatch import ZONE, check, digest, event
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.delivery_bills import _money
from shared.finance.errors import FinanceValidationError
from shared.finance.money import ZERO

LABELS = {"confirmed": "已确认", "settled": "已结算", "paid": "已付款"}
CLAIMS = {"pending": "待审核", "approved": "待申报", "declared": "已申报", "credited": "已核准", "rejected": "已驳回"}


def bounds(month):
    check(isinstance(month, str) and re.fullmatch(r"[1-9]\d{3}-(0[1-9]|1[0-2])", month), "月份无效")
    start = dt.date.fromisoformat(month + "-01")
    check(start <= dt.datetime.now(ZONE).date(), "请选择本月或之前的月份")
    return start, start.replace(day=calendar.monthrange(start.year, start.month)[1])


def _line(row, kind):
    return {
        "id": row["id"],
        "kind": kind,
        "no": row.get("tracking_number") or "、".join(row.get("waybill_nos", [])),
        "claimId": row.get("claim_id"),
        "name": row["fee_name"],
        "date": str(row["business_date"]),
        "state": LABELS[row["status"]],
        "bill": row["id"] if kind == "adjustment" and row["status"] != "confirmed" else row.get("settlement_id"),
        "payable": money(row["amount"]),
        "paymentDate": str(row["payment_date"]) if row["payment_date"] else None,
    }


def summarize(rows, start, end):
    """按业务发生和付款两个维度计算。跨月收付只扣一次，未核实日期不填零。"""
    opening = paid = accrued = historical = outstanding = ZERO
    items, unknown = [], []
    for row in rows:
        day = dt.date.fromisoformat(row["date"])
        if day > end:
            continue
        if row["state"] == "待核":
            if day >= start:
                items.append(row)
            continue
        value = Decimal(row["payable"])
        date = row.get("paymentDate")
        if day < start:
            opening += value
        else:
            accrued += value
        if row["state"] == "已付款":
            if not date:
                historical += value
                unknown.append(row)
                if day < start:
                    continue
            else:
                payment = dt.date.fromisoformat(date)
                check(payment >= day, "存在早于业务日期的付款，请联系办公室核对")
                if payment < start:
                    opening -= value
                elif payment <= end:
                    paid += value
        else:
            outstanding += value
        if day >= start or (date and start.isoformat() <= date <= end.isoformat()):
            items.append(row)
    items.sort(key=lambda r: (r["date"], r["kind"], r["no"], r.get("id", 0)), reverse=True)
    report = {
        "opening": None if any(r["date"] < start.isoformat() for r in unknown) else money(opening),
        "accrued": money(accrued),
        "paid": None if unknown else money(paid),
        "knownPaid": money(paid),
        "closing": None if unknown else money(opening + accrued - paid),
        "unverifiedPaid": money(historical),
        "unverifiedCount": len(unknown),
        "outstanding": money(outstanding),
    }
    digest_rows = [row for row in items if row["state"] != "待核"]
    return {
        "summary": report,
        "items": items,
        "unknownPayments": unknown,
        "digest": digest(json_text([start, report, digest_rows, unknown])),
    }


def daily_account(rows, today):
    """今日按计费日，余额和待确认跨月。收款只列示，不计入司机应付。"""
    booked = [r for r in rows if r["date"] <= today]
    delivered = [r for r in booked if r["date"] == today and r["kind"] == "delivery"]
    confirmed = [r for r in delivered if r["state"] != "待核"]
    pending = [r for r in booked if r["state"] == "待核"]
    unpaid = [r for r in booked if r["state"] in ("已确认", "已结算")]
    estimated = [r for r in pending if r.get("payable") is not None]

    def total(group, *fields):
        if any(r.get(k) is None for r in group for k in fields):
            return None
        return money(sum((Decimal(str(r[k])) for r in group for k in fields), ZERO))

    # 仅当账单已核并且其他分项反算通过时，空派费才表示免派费。
    charged = [r for r in confirmed if r["delivery"] is not None]
    return {
        "date": today,
        "count": len(delivered),
        "confirmedCount": len(confirmed),
        "delivery": total(charged, "delivery") if confirmed else None,
        "value": total(confirmed, "value", "extra") if confirmed else None,
        "collect": total(delivered, "collect") if delivered else None,
        "cod": total(delivered, "cod") if delivered else None,
        "missingCollect": sum(r.get("collect") is None for r in delivered),
        "missingCod": sum(r.get("cod") is None for r in delivered),
        "pendingCount": len(pending),
        "pendingMissing": len(pending) - len(estimated),
        "pending": total(pending, "payable") if pending else None,
        "knownPending": total(estimated, "payable") if estimated else None,
        "balance": total(unpaid, "payable") if len(booked) > len(pending) else None,
        "balanceCount": len(unpaid),
    }


def driver_month(cur, did, month):
    from shared.finance.driver_pickups import driver_pickup_rows

    start, end = bounds(month)
    account = statement(cur, did, with_payment_dates=True)
    rows = [dict(row, kind="delivery", name="派件") for row in account["items"]]
    rows.extend(_line(r, "pickup") for r in driver_pickup_rows(cur, did, dt.date(1000, 1, 1), end))
    cur.execute(
        """SELECT id,claim_id,tracking_number,business_date,fee_name,amount,status,payment_date
        FROM finance_driver_adjustments WHERE driver_id=%s AND business_date<=%s ORDER BY id""",
        (did, end),
    )
    rows.extend(_line(r, "adjustment") for r in fetchall(cur))
    report = summarize(rows, start, end)
    # 货款来自签收运单快照，不属于财务应付或月账版本。先按原财务字段生成摘要。
    for row in rows:
        if row["kind"] == "delivery":
            row["cod"] = account["codByNo"].get(row["no"])
    today = dt.datetime.now(ZONE).date()
    if start <= today <= end:
        report["today"] = daily_account(rows, today.isoformat())
        report["carry"] = [r for r in rows if r["state"] != "已付款" and r["date"] < start.isoformat()]
    cur.execute(
        """SELECT id,tracking_number,kind,fee_name,amount,reason,status,review_note,approved_amount,created_at
        FROM finance_driver_claims WHERE driver_id=%s ORDER BY id DESC""",
        (did,),
    )
    # Never project declaration amounts, actual platform money, other drivers, book or account data.
    payments = {}
    for row in rows:
        if row.get("claimId"):
            payments.setdefault(row["claimId"], []).append(
                {
                    "id": row["id"],
                    "state": row["state"],
                    "date": row["date"],
                    "amount": row["payable"],
                }
            )
    report["claims"] = [
        {
            "id": r["id"],
            "no": r["tracking_number"],
            "kind": r["kind"],
            "name": r["fee_name"],
            "adjustments": payments.get(r["id"], []),
            "amount": money(r["amount"]),
            "reason": r["reason"],
            "state": CLAIMS[r["status"]],
            "note": r["review_note"],
            "approved": money(r["approved_amount"]) if r["kind"] == "other" else None,
            "date": str(r["created_at"])[:10],
        }
        for r in fetchall(cur)
    ]
    cur.execute(
        """SELECT id,digest,status,reason,reply,created_at FROM finance_driver_reconciliations
        WHERE driver_id=%s AND month_start=%s ORDER BY id DESC""",
        (did, start),
    )
    report["responses"] = [
        {
            "id": r["id"],
            "current": r["digest"] == report["digest"],
            "status": r["status"],
            "reason": r["reason"],
            "reply": r["reply"],
            "date": str(r["created_at"])[:10],
        }
        for r in fetchall(cur)
    ]
    report["month"] = month
    return report


def _text(value, limit, label):
    check(isinstance(value, str) and 0 < len(value.strip()) <= limit, f"请填写{label}，不超过 {limit} 字")
    return value.strip()


def _apply(cur, did, data):
    check(set(data) - {"photo"} == {"no", "kind", "name", "amount", "reason", "requestId"}, "申请字段有误")
    photo = data.get("photo")
    check(photo is None or (isinstance(photo, bytes) and 0 < len(photo) <= 4_000_000), "现场照片无效")
    photo_digest = digest(photo) if photo else None
    no, kind, req = data["no"], data["kind"], data["requestId"]
    check(isinstance(no, str) and re.fullmatch(r"[A-Z0-9-]{1,64}", no), "单号有误")
    check(isinstance(req, str) and re.fullmatch(r"[0-9a-f]{32}", req), "操作编号有误")
    check(kind in ("platform", "other"), "费用类型有误")
    name, reason = _text(data["name"], 60, "费用名称"), _text(data["reason"], 200, "申请原因")
    try:
        amount = _money(data["amount"], "申请金额")
    except FinanceValidationError as exc:
        check(False, exc.message)
    check(amount > 0, "申请金额必须大于零")
    cur.execute(
        """SELECT id,tracking_number,kind,fee_name,amount,reason,photo_digest FROM finance_driver_claims
        WHERE driver_id=%s AND request_id=%s FOR UPDATE""",
        (did, req),
    )
    previous = fetchone(cur)
    if previous:
        check(
            (
                previous["tracking_number"],
                previous["kind"],
                previous["fee_name"],
                previous["amount"],
                previous["reason"],
                previous["photo_digest"],
            )
            == (no, kind, name, amount, reason, photo_digest),
            "此操作编号已用于其他申请",
        )
        return {"id": previous["id"]}
    cur.execute("SELECT driver_id,status FROM finance_delivery_bill_items WHERE tracking_number=%s FOR UPDATE", (no,))
    bill = fetchone(cur)
    if not bill or bill["driver_id"] != did:
        check(not bill or (bill["driver_id"] is None and bill["status"] != "confirmed"), "请先核对这票的司机归属")
        cur.execute(
            """SELECT t.tracking_number FROM driver_tasks t JOIN driver_proofs p
            ON p.id=t.proof_id AND p.driver_id=t.driver_id AND p.tracking_number=t.tracking_number
            WHERE t.tracking_number=%s AND t.driver_id=%s FOR UPDATE""",
            (no, did),
        )
        check(fetchone(cur), "只能申请本人已交照片或财务分配的运单")
    cur.execute(
        """SELECT id FROM finance_driver_claims WHERE driver_id=%s AND tracking_number=%s
        AND kind=%s AND fee_name=%s AND active_claim=1 FOR UPDATE""",
        (did, no, kind, name),
    )
    check(not fetchone(cur), "此票同名费用已申请，请先查看处理进度")
    cur.execute(
        """INSERT INTO finance_driver_claims(driver_id,tracking_number,kind,fee_name,amount,reason,request_id,photo,photo_digest)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (did, no, kind, name, amount, reason, req, photo, photo_digest),
    )
    key = cur.lastrowid
    event(cur, f"driver:{did}", "fee_request", no, f"#{key}")
    return {"id": key}


def mobile_ledger(cur, did, action, data):
    if action == "apply-fee":
        return _apply(cur, did, data)
    if action == "monthly":
        check(set(data) == {"month"}, "月账查询字段有误")
        return driver_month(cur, did, data["month"])
    check(action == "reconcile" and set(data) == {"month", "digest", "status", "reason"}, "对账内容有误")
    month, status = data["month"], data["status"]
    check(status in ("confirmed", "disputed"), "对账操作有误")
    reason = _text(data["reason"], 200, "异议原因") if status == "disputed" else None
    report = driver_month(cur, did, month)
    check(report["digest"] == data["digest"], "账单已变化，请刷新后重新核对")
    for r in report["responses"]:
        if r["current"] and r["status"] == status and r["reason"] == reason:
            return {"id": r["id"]}
        check(r["status"] != "disputed", "已有异议待办公室回复")
    if status == "confirmed":
        check(not report["unknownPayments"], "历史付款日期待核，暂不能确认")
        check(
            any(row["state"] != "待核" for row in report["items"]) or Decimal(report["summary"]["opening"]),
            "本月没有可确认的账目",
        )
    cur.execute(
        """INSERT INTO finance_driver_reconciliations(driver_id,month_start,digest,status,reason,summary_json)
        VALUES(%s,%s,%s,%s,%s,%s)""",
        (did, month + "-01", report["digest"], status, reason, json_text(report["summary"])),
    )
    key = cur.lastrowid
    event(cur, f"driver:{did}", "reconcile", detail=f"#{key} {month} {status}")
    return {"id": key}
