"""Single-driver read model. Finance confirmation and settlement lines are authoritative."""

import json
from decimal import Decimal
from shared.driver_dispatch import numeric_text
from shared.finance.delivery_bills import to_pay_from_types


def money(value):
    return None if value is None else format(Decimal(str(value)), "f")


def statement(cur, did, *, with_payment_dates=False):
    cur.execute(
        """SELECT t.tracking_number,t.estimate,t.calculated_at,t.details,p.created_at,
           (t.calculated_at>UTC_TIMESTAMP()-INTERVAL 35 MINUTE) fresh,
           i.driver_id assigned,i.status billing,i.entry_source,i.driver_edited,i.arrival_date FROM driver_tasks t
           JOIN driver_proofs p ON p.id=t.proof_id AND p.driver_id=t.driver_id AND p.tracking_number=t.tracking_number
           LEFT JOIN finance_delivery_bill_items i ON i.tracking_number=t.tracking_number COLLATE utf8mb4_unicode_ci
           WHERE t.driver_id=%s ORDER BY p.created_at DESC""",
        (did,),
    )
    records = {}
    cod_by_no = {}
    for r in cur.fetchall():
        estimate = json.loads(r["estimate"] or "{}") if r["fresh"] else {}
        if r["assigned"] not in (None, did) or (r["billing"] == "confirmed" and r["assigned"] != did):
            estimate = {"reason": "财务归属待核"}
        elif r["billing"] == "open" and (r["entry_source"] == "manual" or r["driver_edited"]):
            estimate = {"reason": "手工费用待填" if r["entry_source"] == "manual" else "人工调整待确认",
                        "date": str(r["arrival_date"]) if r["arrival_date"] else None}
        # 运单 collect 是货款，派件账单 collect 是到付运费，两者不能互相补值。
        details = json.loads(r["details"] or "{}")
        if with_payment_dates and r["assigned"] in (None, did):
            cod_by_no[r["tracking_number"]] = numeric_text(details.get("collect"))
        pricing_date = estimate.pop("date", None)
        records[r["tracking_number"]] = dict(
            no=r["tracking_number"],
            date=pricing_date or str(r["created_at"])[:10],
            state="待核",
            freightPay=details.get("pay"),
            **estimate,
        )
    payment_column = ",s.payment_date,i.date_source" if with_payment_dates else ""
    cur.execute(
        f"""SELECT i.tracking_number,i.arrival_date,i.settlement_id,i.delivery_fee,i.extra_fee,
        i.value_added_total,i.payable_total,i.ronghui_detail_json,i.driver_to_pay,s.status settled,
        l.delivery_fee line_delivery,l.extra_fee line_extra,l.value_added_total line_value,
        l.payable_total line_payable,l.to_pay_amount line_collect{payment_column}
        FROM finance_delivery_bill_items i
        LEFT JOIN finance_delivery_driver_settlements s ON i.settlement_id=s.id AND s.driver_id=i.driver_id
        LEFT JOIN finance_delivery_driver_settlement_lines l ON l.settlement_id=s.id AND l.tracking_number=i.tracking_number
        WHERE i.driver_id=%s AND i.status='confirmed'""",
        (did,),
    )
    for r in cur.fetchall():
        no = r["tracking_number"]
        link = r["settlement_id"]
        status = r["settled"]
        detail = json.loads(r["ronghui_detail_json"] or "null")
        amounts = (
            (r["line_delivery"], r["line_value"], r["line_extra"], r["line_payable"], r["line_collect"])
            if link
            else (
                r["delivery_fee"],
                r["value_added_total"],
                r["extra_fee"],
                r["payable_total"],
                r["driver_to_pay"] if r["driver_to_pay"] is not None else (
                    to_pay_from_types(detail) if isinstance(detail, list) else None
                ),
            )
        )
        entry = dict(
            no=no,
            date=str(r["arrival_date"]),
            state="已付款" if status == "paid" else "已结算" if link else "已确认",
            bill=link,
        )
        if with_payment_dates:
            entry["paymentDate"] = str(r["payment_date"]) if r["payment_date"] else None
            entry["dateSource"] = r["date_source"]
        if (
            (link and status not in ("settled", "paid"))
            or any(x is None for x in amounts[1:4])
            or sum((x for x in amounts[:3] if x is not None), Decimal("0")) != amounts[3]
        ):
            entry.update(state="待核", reason="结算归属或明细待核")
        else:
            entry.update(zip(("delivery", "value", "extra", "payable", "collect"), map(money, amounts)))
        records[no] = entry
    items = sorted(records.values(), key=lambda x: (x["date"], x["no"]), reverse=True)
    due = [r for r in items if r["state"] in ("已确认", "已结算")]
    pending = [r for r in items if r["state"] == "待核"]

    def total(group, key):
        return money(sum((Decimal(r[key]) for r in group if r.get(key) is not None), Decimal(0)))

    def subtotal(group, key):
        if group and all(r.get(key) is None for r in group):
            return None
        return total(group, key)

    return {
        **({"codByNo": cod_by_no} if with_payment_dates else {}),
        "items": items,
        "balance": total(due, "payable"),
        "delivery": total(due, "delivery"),
        "value": total(due, "value"),
        "extra": total(due, "extra"),
        "collect": subtotal(due, "collect"),
        "missingCollect": sum(r["collect"] is None for r in due),
        "pending": subtotal(pending, "payable"),
        "preview": {key: subtotal(pending, key) for key in ("delivery", "value", "extra", "collect")}
        if pending
        else None,
        "missing": sum(r.get("payable") is None for r in pending),
    }
