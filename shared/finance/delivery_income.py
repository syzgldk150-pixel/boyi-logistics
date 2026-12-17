"""融辉大祥S站按票核收。只核对来源，不重算或覆盖司机的应付快照。"""

import datetime as dt
import json
from collections.abc import Mapping
from decimal import Decimal

from shared.finance.business import require
from shared.finance.db import fetchall, json_text
from shared.finance.delivery_bills import DELIVERY_FEE_TYPE, TO_PAY_TYPE, settlement_entries, type_counted
from shared.finance.models import month_bounds, parse_date, parse_month
from shared.finance.errors import FinanceError
from shared.finance.driver_finance import driver_visibility


def income_rows(codes, rows, settings):
    require(isinstance(rows, list), "融辉结算明细响应异常。")
    facts = {code: {} for code in codes}
    issues = {}
    seen = {}
    for raw in rows:
        require(isinstance(raw, Mapping), "融辉结算明细响应异常。")
        if str(raw.get("BL_DEL") or "").strip() == "是":
            continue
        code = str(raw.get("BILL_CODE") or "").strip().upper()
        require(code in facts, "融辉流水缺少单号或返回了其他运单。")
        ref = str(raw.get("BALANCE_ORDER") or "").strip()
        if not ref or len(ref) > 128:
            issues[code] = "融辉流水号缺失或过长"
            continue
        key = ref.casefold()
        if key in seen:
            issues[seen[key]] = issues[code] = "融辉流水号重复，请核实原始明细"
            continue
        seen[key] = code
        try:
            e = settlement_entries([raw])[code][0]
        except FinanceError as exc:
            issues[code] = exc.message[:128]
            continue
        if (
            not e["date"]
            or len(e["type"]) > 128
            or abs(e["amount"]) >= Decimal("1e16")
            or e["amount"] != e["amount"].quantize(Decimal("0.0001"))
        ):
            issues[code] = "结算时间、费用名称或金额精度异常"
            continue
        stamp = dt.datetime.fromisoformat(str(raw["BALANCE_DATE"]).strip())
        if stamp.tzinfo:
            stamp = stamp.astimezone(dt.timezone(dt.timedelta(hours=8))).replace(tzinfo=None)
        # 到付与代收本金不属于网点收入。对应手续费仍按派件设置判断。
        counted = e["type"] not in {TO_PAY_TYPE, "代收货款", "收代收货款", "付代收货款", "派代收货款"} and type_counted(
            e["type"], settings["include_types"], settings["exclude_types"]
        )
        facts[code][ref] = (e["type"], stamp, e["amount"], int(counted))
    for code, group in facts.items():
        n = sum(e[0] == DELIVERY_FEE_TYPE for e in group.values())
        if n != 1:
            issues.setdefault(code, "融辉尚未结算派送费" if not n else "多笔付派送费，需人工核对")
    return facts, issues


def save_income(repo, codes, raw, *, request_id, actor, failed=False):
    if failed:
        facts = {code: {} for code in codes}
        issues = {code: "融辉查询失败，请重新同步" for code in codes}
    else:
        try:
            facts, issues = income_rows(codes, raw, repo.delivery_settings())
        except FinanceError as exc:
            facts = {code: {} for code in codes}
            issues = {code: exc.message[:128] for code in codes}

    def work(c):
        marks = ",".join(["%s"] * len(codes))
        c.execute(
            "SELECT tracking_number FROM finance_delivery_bill_items WHERE tracking_number IN (" + marks + ")"
            " ORDER BY tracking_number FOR UPDATE",
            tuple(codes),
        )
        known = {r["tracking_number"] for r in fetchall(c)}
        require(known == set(codes), "请先保存对应派件运单，再核对收入。")
        c.execute(
            "SELECT tracking_number,balance_order,balance_type,balance_date,amount,included"
            " FROM finance_delivery_income WHERE tracking_number IN (" + marks + ") FOR UPDATE",
            tuple(codes),
        )
        for old in fetchall(c):
            code = old["tracking_number"]
            previous = tuple(old[k] for k in ("balance_type", "balance_date", "amount", "included"))
            if facts[code].pop(old["balance_order"], None) != previous:
                issues.setdefault(code, "原流水发生变化或缺失，请核对原凭证和融辉明细")
        new = [
            (code, ref, *values) for code, group in facts.items() if code not in issues for ref, values in group.items()
        ]
        if new:
            c.executemany(
                "INSERT INTO finance_delivery_income(tracking_number,balance_order,balance_type,balance_date,amount,included)"
                " VALUES(%s,%s,%s,%s,%s,%s)",
                new,
            )
        c.executemany(
            "INSERT INTO finance_delivery_income_checks(tracking_number,checked_at,issue,updated_by)"
            " VALUES(%s,NOW(6),%s,%s) ON DUPLICATE KEY UPDATE checked_at=NOW(6),issue=VALUES(issue),updated_by=VALUES(updated_by)",
            [(code, issues.get(code, ""), actor.label) for code in codes],
        )
        return {
            "checked": len(codes),
            "added": len(new),
            "issues": [{"tracking_number": k, "issue": v} for k, v in issues.items()],
        }

    return repo._write(
        request_id=request_id,
        actor=actor,
        action="delivery_income_sync",
        target_type="delivery_income",
        target_id="ronghui_daxiang_s",
        payload={"codes": codes},
        work=work,
    )


def profit_report(repo, month, search="", driver="", day=""):
    bounds = month_bounds(parse_month(month))
    if day:
        date = parse_date(day, "计费日")
        require(bounds[0] <= date <= bounds[1], "计费日不在当前月份。")
        bounds = (date, date)

    def read(c):
        args = [repo.book_id, repo.book_id, repo.book_id, *bounds]
        sql = (
            "SELECT i.tracking_number,i.arrival_date,i.date_source,i.driver_id,d.name driver_name,i.status,i.delivery_fee,"
            " i.value_added_total,i.extra_fee,i.payable_total,i.settlement_id,h.status settlement_status,h.payment_date,"
            " v.issue,v.checked_at,s.voucher_id cost_voucher,p.reference,p.account_code"
            " FROM finance_delivery_bill_items i LEFT JOIN finance_delivery_drivers d ON d.id=i.driver_id"
            " LEFT JOIN finance_delivery_driver_settlements h ON h.id=i.settlement_id"
            " LEFT JOIN finance_delivery_income_checks v ON v.tracking_number=i.tracking_number"
            " LEFT JOIN finance_voucher_sources s ON s.kind='delivery' AND s.source_id=h.id AND s.active=1"
            " LEFT JOIN finance_driver_payments p ON p.kind='delivery' AND p.source_id=h.id"
            " WHERE (h.book_id IS NULL OR h.book_id=%s) AND (s.book_id IS NULL OR s.book_id=%s)"
            " AND NOT EXISTS (SELECT 1 FROM finance_delivery_income f WHERE f.tracking_number=i.tracking_number AND f.book_id<>%s)"
            " AND i.arrival_date BETWEEN %s AND %s"
        )
        sql+=driver_visibility(repo.book_id,"delivery_income")
        if search:
            sql += " AND i.tracking_number=%s"
            args.append(search.strip().upper())
        if driver:
            sql += " AND d.name=%s"
            args.append(driver.strip())
        c.execute(sql + " ORDER BY i.arrival_date,i.tracking_number", tuple(args))
        rows = {r["tracking_number"]: {**r, "details": [], "adjustments": []} for r in fetchall(c)}
        codes = list(rows)
        for offset in range(0, len(codes), 500):
            batch = tuple(codes[offset : offset + 500])
            marks = ",".join(["%s"] * len(batch))
            c.execute(
                "SELECT f.tracking_number,f.balance_type,f.balance_order,f.balance_date,f.amount,f.included,s.voucher_id"
                " FROM finance_delivery_income f LEFT JOIN finance_voucher_sources s ON s.kind='delivery_income'"
                " AND s.source_id=f.id AND s.active=1 AND s.book_id=%s WHERE f.tracking_number IN (" + marks + ")"
                " ORDER BY f.balance_date,f.id",
                (repo.book_id, *batch),
            )
            for f in fetchall(c):
                rows[f["tracking_number"]]["details"].append(f)
            c.execute(
                "SELECT a.id,a.tracking_number,a.amount,a.fee_name,a.business_date,a.status,a.payment_date,s.voucher_id"
                " FROM finance_driver_adjustments a LEFT JOIN finance_voucher_sources s ON s.kind='adjustment'"
                " AND s.source_id=a.id AND s.active=1 AND s.book_id=%s WHERE a.tracking_number IN (" + marks + ")"
                " AND (a.book_id IS NULL OR a.book_id=%s)",
                (repo.book_id, *batch, repo.book_id),
            )
            for adj in fetchall(c):
                rows[adj["tracking_number"]]["adjustments"].append(adj)
        totals = {"count": len(rows), "ready": 0, "income": Decimal(0), "cost": Decimal(0), "profit": Decimal(0)}
        for row in rows.values():
            if row["checked_at"] is None:
                row["issue"] = "尚未同步平台实结"
            income = None if row["issue"] else sum((f["amount"] for f in row["details"] if f["included"]), Decimal(0))
            cost = None
            if row["status"] == "confirmed" and row["payable_total"] is not None:
                cost = row["payable_total"] + sum(x["amount"] for x in row["adjustments"])
            else:
                row["issue"] = row["issue"] or "司机费用待确认"
            profit = None
            if cost is not None and income is not None:
                profit = income - cost
                totals["ready"] += 1
                totals["income"] += income
                totals["cost"] += cost
                totals["profit"] += profit
            row.update(income=income, cost=cost, profit=profit)
        require(totals["profit"] == totals["income"] - totals["cost"], "派件合计不平。")
        return json.loads(json_text({"rows": list(rows.values()), "totals": totals}))

    return repo._read(read)
