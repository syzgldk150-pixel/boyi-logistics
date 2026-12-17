"""Use the existing delivery bill builder to price proofs not yet confirmed by finance."""

import asyncio
import datetime as dt
import json

from agent.tms_runtime.platform_prepay_bills import delivery_bill_settlements_async
from shared.driver_dispatch import ZONE
from shared.finance.delivery_bills import (
    SETTLEMENT_ACCOUNT_ID,
    build_bill,
    settlement_entries,
)


def estimates(finance, arrivals, platform, owners, settings):
    codes = list(owners)
    original = finance.delivery_items(codes)
    inputs = {
        code: {**original.get(code, {}), "driver_id": did}
        for code, did in owners.items()
        if original.get(code, {}).get("driver_id") in (did, None)
        and original.get(code, {}).get("status") != "confirmed"
        and original.get(code, {}).get("entry_source") != "manual"
        and not original.get(code, {}).get("driver_edited")
    }
    if not isinstance(platform.get("rows"), list):
        raise ValueError("结算查询响应不完整")
    methods = platform.get("delivery_methods", {})
    if not isinstance(methods, dict) or not set(methods).issubset(owners):
        raise ValueError("配送方式与查询单号不符")
    if not inputs:
        return {code: {"reason": "司机费用由办公室核定"} for code in codes}
    report = build_bill(
        delivery_methods=methods,
        arrivals=arrivals["arrivals"],
        settlements=settlement_entries(platform["rows"]),
        known_arrivals=arrivals["known"],
        missing_dates=arrivals["missing_dates"],
        settings=settings,
        rules=finance.delivery_rules(),
        items=inputs,
        codes=list(inputs),
        drivers=finance.delivery_driver_names(),
    )
    result = {code: {"reason": "融辉未结算或到货日期待核"} for code in codes}
    for no in set(codes) - set(inputs):
        result[no] = {"reason": "司机费用由办公室核定"}
    for absent in report["missing_in_arrival"]:
        if absent["tracking_number"] in inputs:
            result[absent["tracking_number"]] = {"reason": "派费结算日期或配送方式待核"}
    for row in report["rows"]:
        no = row["tracking_number"]
        if no not in inputs:
            continue
        if not row["can_confirm"]:
            result[no] = {"reason": "重量或派费规则待核"}
        else:
            result[no] = dict(
                delivery=row["delivery_fee"],
                value=row["value_added_total"],
                extra=row["extra_fee"],
                payable=row["payable_total"],
                collect=row["to_pay_amount"],
                rule=row["delivery_rule_id"],
                date=row["arrival_date"],
                dateSource=row["date_source"],
            )
    return result


async def calculate(connection, finance, arrivals_reader, invocations):
    def pending():
        with connection() as cur:
            cur.execute("""SELECT t.tracking_number,t.driver_id,t.proof_id FROM driver_tasks t
                LEFT JOIN finance_delivery_bill_items b ON b.tracking_number=t.tracking_number COLLATE utf8mb4_unicode_ci
                WHERE t.proof_id IS NOT NULL AND (b.status IS NULL OR
                (b.status<>'confirmed' AND b.entry_source<>'manual' AND NOT b.driver_edited))
                AND (t.calculated_at IS NULL OR t.calculated_at<UTC_TIMESTAMP()-INTERVAL 15 MINUTE)
                ORDER BY t.calculated_at LIMIT 200""")
            return cur.fetchall()

    batch = await asyncio.to_thread(pending)
    if not batch:
        return
    today = dt.datetime.now(ZONE).date()

    def save(result):
        with connection() as cur:
            for task in batch:
                no = task["tracking_number"]
                cur.execute(
                    """UPDATE driver_tasks SET estimate=%s,calculated_at=UTC_TIMESTAMP()
                    WHERE tracking_number=%s AND driver_id=%s AND proof_id=%s""",
                    (
                        json.dumps(result.get(no, {"reason": "计费明细待核"})),
                        no,
                        task["driver_id"],
                        task["proof_id"],
                    ),
                )

    try:
        settings = await asyncio.to_thread(finance.delivery_settings)
        owners = {r["tracking_number"]: r["driver_id"] for r in batch}
        arrivals = await asyncio.to_thread(arrivals_reader, list(owners), today)
        known = set(arrivals["known"]) | {row["tracking_number"] for row in arrivals["arrivals"]}
        params = {"account_id": SETTLEMENT_ACCOUNT_ID, "codes": list(owners),
                  "missing_arrival_codes": [code for code in owners if code not in known]}
        platform = await invocations.call_read(
            operation="delivery-bill-settlements",
            account_ids=(SETTLEMENT_ACCOUNT_ID,),
            handler=lambda: delivery_bill_settlements_async(params, 150),
        )
        result = await asyncio.to_thread(estimates, finance, arrivals, platform, owners, settings)
    except Exception:
        result = {r["tracking_number"]: {"reason": "结算或计费查询失败，等待重新核对"} for r in batch}
    await asyncio.to_thread(save, result)
