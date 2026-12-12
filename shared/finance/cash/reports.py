"""资金报表（财务第③期，2026-12-05 用户选“现金银行统计、流水查询、资金分析、余额调节表”）.

全部读总账里资金科目的有效分录（日记账生成的和手工凭证里的都算），只读：
- 现金银行统计（资金日报）：每个资金账户的上期余额、本期收入、本期支出、本期余额、收入笔数、支出笔数，按类型小计。
- 现金银行流水查询：所选账户（默认全部）在日期内的每一笔，可按摘要、对方户名、收支类型筛选。
- 资金分析：各账户期末余额、按日或按月的收支波动、收入和支出按收支类型的构成。
余额调节表在 reconcile.py。
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

from shared.finance.gl.period_sql import ACTIVITY, CARRY, MOVEMENT
from shared.finance.cash.setup import FUND_KINDS
from shared.finance.db import fetchall
from shared.finance.errors import FinanceValidationError
from shared.finance.gl.vouchers import amount_text
from shared.finance.models import optional_text, parse_account_code, parse_date

ZERO = Decimal("0")
MAX_FLOW_ROWS = 3000


def _range(date_from: Any, date_to: Any, *, max_days: int = 366) -> tuple[dt.date, dt.date]:
    start, end = parse_date(date_from, "开始日期"), parse_date(date_to, "结束日期")
    if end < start or (end - start).days > max_days:
        raise FinanceValidationError("日期范围最多一年。")
    return start, end


class CashReportsMixin:
    @staticmethod
    def _fund_totals(cursor: Any, start: dt.date, end: dt.date) -> dict[str, dict[str, Any]]:
        cursor.execute(
            "SELECT f.account_code,"
            f" COALESCE(SUM(IF({CARRY}, g.debit - g.credit, 0)), 0) AS opening,"
            f" COALESCE(SUM(IF({ACTIVITY}, g.debit, 0)), 0) AS income,"
            f" COALESCE(SUM(IF({ACTIVITY}, g.credit, 0)), 0) AS expense,"
            f" COALESCE(SUM({ACTIVITY} AND g.debit > 0), 0) AS in_count,"
            f" COALESCE(SUM({ACTIVITY} AND g.credit > 0), 0) AS out_count"
            " FROM finance_fund_accounts f LEFT JOIN finance_gl_entries g ON g.account_code=f.account_code AND g.is_cancelled=0"
            " AND g.posting_date <= %s LEFT JOIN finance_vouchers v ON v.id=g.voucher_id GROUP BY f.account_code",
            (start, start, start, start, start, end),
        )
        return {row["account_code"]: row for row in fetchall(cursor)}

    def cash_summary(self, *, date_from: Any, date_to: Any) -> dict[str, Any]:
        start, end = _range(date_from, date_to)

        def work(cursor: Any) -> dict[str, Any]:
            totals = self._fund_totals(cursor, start, end)
            groups: dict[str, dict[str, Any]] = {}
            grand = {"opening": ZERO, "income": ZERO, "expense": ZERO, "closing": ZERO, "in_count": 0, "out_count": 0}
            for fund in self._fund_rows(cursor):
                row = totals.get(fund["account_code"]) or {}
                opening, income, expense = (Decimal(row.get(key) or 0) for key in ("opening", "income", "expense"))
                if not fund["is_enabled"] and not (opening or income or expense):
                    continue
                item = {"account_code": fund["account_code"], "display_name": fund["display_name"], "kind": fund["kind"],
                        "opening": opening, "income": income, "expense": expense, "closing": opening + income - expense,
                        "in_count": int(row.get("in_count") or 0), "out_count": int(row.get("out_count") or 0)}
                group = groups.setdefault(fund["kind"], {"kind": fund["kind"], "kind_text": FUND_KINDS[fund["kind"]], "rows": [],
                                                         "opening": ZERO, "income": ZERO, "expense": ZERO, "closing": ZERO,
                                                         "in_count": 0, "out_count": 0})
                group["rows"].append(item)
                for key in ("opening", "income", "expense", "closing", "in_count", "out_count"):
                    group[key] += item[key]
                    grand[key] += item[key]
            return {"date_from": start.isoformat(), "date_to": end.isoformat(),
                    "groups": [_money_view(group, nested=True) for group in groups.values()], "total": _money_view(grand)}

        return self._read(work)

    def cash_flows(self, *, date_from: Any, date_to: Any, account_code: Any = None, query: Any = None,
                   direction: Any = None, category_id: Any = None) -> dict[str, Any]:
        start, end = _range(date_from, date_to)
        code = parse_account_code(account_code) if account_code else None
        text = optional_text(query, "关键字", 64)
        if direction not in (None, "", "in", "out"):
            raise FinanceValidationError("收支方向无效。")
        category = int(category_id) if category_id not in (None, "") else None

        def work(cursor: Any) -> dict[str, Any]:
            conditions, params = [MOVEMENT, "g.is_cancelled=0", "g.posting_date BETWEEN %s AND %s"], [start, end]
            if code:
                conditions.append("g.account_code=%s")
                params.append(code)
            if direction == "in":
                conditions.append("g.debit > 0")
            elif direction == "out":
                conditions.append("g.credit > 0")
            if category:
                conditions.append("l.cash_category_id=%s")
                params.append(category)
            if text:
                conditions.append("(g.summary LIKE %s OR l.counterparty_name LIKE %s OR c.name LIKE %s)")
                params += [f"%{text}%"] * 3
            cursor.execute(
                "SELECT g.id, g.posting_date, g.account_code, f.display_name, g.debit, g.credit, g.summary, v.voucher_no, v.voucher_type,"
                " l.counterparty_name, c.name AS category_name"
                " FROM finance_gl_entries g JOIN finance_fund_accounts f ON f.account_code=g.account_code"
                " JOIN finance_vouchers v ON v.id=g.voucher_id LEFT JOIN finance_voucher_lines l ON l.id=g.voucher_line_id"
                " LEFT JOIN finance_cash_categories c ON c.id=l.cash_category_id"
                f" WHERE {' AND '.join(conditions)} ORDER BY g.posting_date, g.id LIMIT %s",
                (*params, MAX_FLOW_ROWS + 1),
            )
            rows = fetchall(cursor)
            truncated = len(rows) > MAX_FLOW_ROWS
            rows = rows[:MAX_FLOW_ROWS]
            income = sum((Decimal(r["debit"]) for r in rows), ZERO)
            expense = sum((Decimal(r["credit"]) for r in rows), ZERO)
            return {"date_from": start.isoformat(), "date_to": end.isoformat(), "truncated": truncated,
                    "income": amount_text(income), "expense": amount_text(expense), "count": len(rows),
                    "rows": [{"id": int(r["id"]), "posting_date": r["posting_date"].isoformat(), "account_code": r["account_code"],
                              "display_name": r["display_name"], "summary": r["summary"], "voucher_no": r["voucher_no"],
                              "source": "journal" if r["voucher_type"] == "journal" else "voucher",
                              "counterparty_name": r["counterparty_name"], "category_name": r["category_name"],
                              "income": amount_text(Decimal(r["debit"])) if Decimal(r["debit"]) else None,
                              "expense": amount_text(Decimal(r["credit"])) if Decimal(r["credit"]) else None} for r in rows]}

        return self._read(work)

    def cash_analysis(self, *, date_from: Any, date_to: Any) -> dict[str, Any]:
        start, end = _range(date_from, date_to)
        by_month = (end - start).days > 62

        def work(cursor: Any) -> dict[str, Any]:
            totals = self._fund_totals(cursor, start, end)
            accounts = []
            for fund in self._fund_rows(cursor, enabled_only=True):
                row = totals.get(fund["account_code"]) or {}
                closing = Decimal(row.get("opening") or 0) + Decimal(row.get("income") or 0) - Decimal(row.get("expense") or 0)
                accounts.append({"account_code": fund["account_code"], "display_name": fund["display_name"], "kind": fund["kind"],
                                 "closing": amount_text(closing)})
            bucket = "DATE_FORMAT(g.posting_date, '%%Y-%%m')" if by_month else "DATE_FORMAT(g.posting_date, '%%Y-%%m-%%d')"
            cursor.execute(
                f"SELECT {bucket} AS bucket, SUM(g.debit) AS income, SUM(g.credit) AS expense"
                " FROM finance_gl_entries g JOIN finance_fund_accounts f ON f.account_code=g.account_code"
                " JOIN finance_vouchers v ON v.id=g.voucher_id"
                f" WHERE {MOVEMENT} AND g.is_cancelled=0 AND g.posting_date BETWEEN %s AND %s"
                " AND NOT EXISTS (SELECT 1 FROM finance_voucher_lines o JOIN finance_fund_accounts fo"
                "   ON fo.account_code=o.account_code WHERE o.voucher_id=v.id AND o.id<>g.voucher_line_id)"
                " GROUP BY bucket ORDER BY bucket",
                (start, end),
            )
            series = [{"bucket": r["bucket"], "income": amount_text(Decimal(r["income"] or 0)),
                       "expense": amount_text(Decimal(r["expense"] or 0))} for r in fetchall(cursor)]
            cursor.execute(
                "SELECT IF(g.debit > 0, 'in', 'out') AS side, COALESCE(c.name, '其他（凭证录入）') AS name,"
                " SUM(g.debit + g.credit) AS amount"
                " FROM finance_gl_entries g JOIN finance_fund_accounts f ON f.account_code=g.account_code"
                " LEFT JOIN finance_voucher_lines l ON l.id=g.voucher_line_id LEFT JOIN finance_cash_categories c ON c.id=l.cash_category_id"
                " JOIN finance_vouchers v ON v.id=g.voucher_id"
                f" WHERE {MOVEMENT} AND g.is_cancelled=0 AND g.posting_date BETWEEN %s AND %s AND COALESCE(c.is_transfer, 0)=0"
                " GROUP BY side, name ORDER BY amount DESC",
                (start, end),
            )
            composition: dict[str, list[dict[str, Any]]] = {"in": [], "out": []}
            for r in fetchall(cursor):
                composition[r["side"]].append({"name": r["name"], "amount": amount_text(Decimal(r["amount"]))})
            return {"date_from": start.isoformat(), "date_to": end.isoformat(), "granularity": "month" if by_month else "day",
                    "accounts": accounts, "series": series, "composition": composition,
                    "note": "收支波动和构成不含资金账户之间的内部转账。"}

        return self._read(work)


def _money_view(item: dict[str, Any], *, nested: bool = False) -> dict[str, Any]:
    view = {key: (amount_text(value) if isinstance(value, Decimal) else value) for key, value in item.items() if key != "rows"}
    if nested:
        view["rows"] = [_money_view(row) for row in item["rows"]]
    return view
