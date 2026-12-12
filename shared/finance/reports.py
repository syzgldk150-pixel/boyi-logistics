"""Financial statements read only from the GL (P5).

利润表 excludes the month-end closing vouchers (they only move profit to
本年利润); 资产负债表 includes everything and adds profit not yet closed to
未分配利润 so it balances in open months; 现金流量表 (direct method) attributes
each fund movement to its counter accounts' cash-flow category. Statement
lines come from ``finance_report_lines`` (first-level account → line).
"""

from __future__ import annotations

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from shared.finance.db import fetchall, fetchone, row_dict
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import month_bounds, parse_date, parse_month

ZERO = Decimal("0")
PL_LINES = (
    ("revenue", "一、营业收入", 1), ("cost", "减：营业成本", -1), ("taxes", "税金及附加", -1),
    ("selling_expense", "销售费用", -1), ("admin_expense", "管理费用", -1), ("finance_expense", "财务费用", -1),
    ("other_operating", "其他经营损益", 1),
)
PL_BELOW = (("non_operating_income", "加：营业外收入", 1), ("non_operating_expense", "减：营业外支出", -1))
# 所得税费用（5801，财务第②期 2026-12-05 起计提）在利润总额之后扣除。
AMOUNT_KEYS = tuple(key for key, _, _ in (*PL_LINES, *PL_BELOW)) + ("income_tax",)
BS_ASSET_LINES = (("cash", "货币资金"), ("receivables", "应收账款"), ("prepayments", "预付账款"),
                  ("other_receivables", "其他应收款"), ("fixed_assets", "固定资产账面价值"),
                  ("fixed_assets_clearing", "固定资产清理"), ("other_assets", "其他资产"))
BS_LIABILITY_LINES = (("payables", "应付账款"), ("advances_received", "预收账款"), ("payroll_payable", "应付职工薪酬"),
                      ("taxes_payable", "应交税费"), ("other_payables", "其他应付款"), ("other_liabilities", "其他负债"))
BS_EQUITY_LINES = (("paid_in_capital", "实收资本"), ("retained_earnings", "未分配利润（含本年利润）"), ("other_equity", "其他权益"))
SPLIT_DIMENSIONS = ("site_code", "business_line")


def _text(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP):.4f}"


class StatementsMixin:
    @staticmethod
    def _accounts_with_lines(cursor: Any) -> dict[str, dict[str, Any]]:
        cursor.execute(
            "SELECT a.code, a.name, a.parent_code, a.root_type, a.account_type, a.normal_balance, a.cash_flow_category,"
            " a.is_group, r.statement, r.line_key FROM finance_accounts a LEFT JOIN finance_report_lines r ON r.account_code=a.code"
        )
        rows = {row["code"]: row for row in fetchall(cursor)}
        for row in rows.values():
            top = row
            while top["parent_code"]:
                top = rows[top["parent_code"]]
            row["top_code"] = top["code"]
            row["top_line"] = top["line_key"]
        return rows

    @staticmethod
    def _movements(cursor: Any, start: dt.date | None, end: dt.date, *, exclude_closing: bool) -> dict[str, tuple[Decimal, Decimal]]:
        conditions = ["g.is_cancelled=0", "g.posting_date <= %s"]
        params: list[Any] = [end]
        if start is not None:
            conditions.append("g.posting_date >= %s")
            params.append(start)
        if exclude_closing:
            conditions.append("v.voucher_type <> 'closing'")
        cursor.execute(
            "SELECT g.account_code, COALESCE(SUM(g.debit), 0) AS d, COALESCE(SUM(g.credit), 0) AS c FROM finance_gl_entries g"
            f" JOIN finance_vouchers v ON v.id=g.voucher_id WHERE {' AND '.join(conditions)} GROUP BY g.account_code",
            tuple(params),
        )
        return {row["account_code"]: (Decimal(row["d"]), Decimal(row["c"])) for row in fetchall(cursor)}

    # ---------- profit and loss ----------
    @staticmethod
    def _add_pl(amounts: dict[str, Decimal], account: dict[str, Any], debit: Decimal, credit: Decimal) -> None:
        line = account["top_line"] or "other_operating"
        # Revenue-like lines show credit - debit; expense lines show debit - credit.
        amounts[line] += (credit - debit) if line in ("revenue", "non_operating_income", "other_operating") else (debit - credit)

    def _profit_loss_amounts(self, cursor: Any, start: dt.date, end: dt.date, accounts: dict[str, dict[str, Any]],
                             *, year_to_date: bool = False) -> dict[str, Decimal]:
        amounts = {key: ZERO for key in AMOUNT_KEYS}
        movements = [self._movements(cursor, start, end, exclude_closing=True)]
        if year_to_date:
            # Year to date in the start year of a mid-year start: add the entered 本年累计.
            movements.append(self._opening_ytd(cursor, start.year))
        for moved in movements:
            for code, (debit, credit) in moved.items():
                if accounts[code]["root_type"] == "profit_loss":
                    self._add_pl(amounts, accounts[code], debit, credit)
        return amounts

    def _profit_loss_by_dimension(self, cursor: Any, start: dt.date, end: dt.date, accounts: dict[str, dict[str, Any]],
                                  dimension: str) -> dict[str, dict[str, Decimal]]:
        """P&L line amounts per value of one GL dimension ('' = not specified)."""

        cursor.execute(
            f"SELECT g.account_code, COALESCE(g.{dimension}, '') AS dim, COALESCE(SUM(g.debit), 0) AS d, COALESCE(SUM(g.credit), 0) AS c"
            " FROM finance_gl_entries g JOIN finance_vouchers v ON v.id=g.voucher_id JOIN finance_accounts a ON a.code=g.account_code"
            " WHERE g.is_cancelled=0 AND v.voucher_type <> 'closing' AND a.root_type='profit_loss' AND g.posting_date BETWEEN %s AND %s"
            f" GROUP BY g.account_code, COALESCE(g.{dimension}, '')", (start, end),
        )
        result: dict[str, dict[str, Decimal]] = {}
        for row in fetchall(cursor):
            amounts = result.setdefault(row["dim"], {key: ZERO for key in AMOUNT_KEYS})
            self._add_pl(amounts, accounts[row["account_code"]], Decimal(row["d"]), Decimal(row["c"]))
        return result

    @staticmethod
    def _profit_loss_lines(amounts: dict[str, Decimal]) -> tuple[list[dict[str, Any]], Decimal]:
        lines = []
        operating = ZERO
        for key, label, sign in PL_LINES:
            operating += amounts[key] * sign
            lines.append({"key": key, "label": label, "amount": amounts[key]})
        lines.append({"key": "operating_profit", "label": "二、营业利润", "amount": operating, "subtotal": True})
        total = operating
        for key, label, sign in PL_BELOW:
            total += amounts[key] * sign
            lines.append({"key": key, "label": label, "amount": amounts[key]})
        lines.append({"key": "total_profit", "label": "三、利润总额", "amount": total, "subtotal": True})
        lines.append({"key": "income_tax", "label": "减：所得税费用", "amount": amounts["income_tax"]})
        total -= amounts["income_tax"]
        lines.append({"key": "net_profit", "label": "四、净利润", "amount": total, "subtotal": True})
        return lines, total

    def _profit_loss_in(self, cursor: Any, month: str) -> dict[str, Any]:
        start, end = month_bounds(month)
        accounts = self._accounts_with_lines(cursor)
        month_lines, month_profit = self._profit_loss_lines(self._profit_loss_amounts(cursor, start, end, accounts))
        year_lines, year_profit = self._profit_loss_lines(self._profit_loss_amounts(cursor, dt.date(start.year, 1, 1), end, accounts,
                                                                                  year_to_date=True))
        rows = [{"key": m["key"], "label": m["label"], "subtotal": bool(m.get("subtotal")), "month": _text(m["amount"]),
                 "year_to_date": _text(y["amount"])} for m, y in zip(month_lines, year_lines)]
        return {"month": month, "rows": rows, "net_profit": _text(month_profit), "net_profit_ytd": _text(year_profit)}

    def profit_loss(self, month: Any, *, split: Any = None, scope: Any = "month") -> dict[str, Any]:
        """利润表; with ``split`` (site_code / business_line) one column per dimension value plus 合计."""

        month = parse_month(month)
        if split in (None, ""):
            return self._read(lambda cursor: self._profit_loss_in(cursor, month))
        if split not in SPLIT_DIMENSIONS or scope not in ("month", "year"):
            raise FinanceValidationError("拆分维度或期间范围无效。")
        start, end = month_bounds(month)
        if scope == "year":
            start = dt.date(start.year, 1, 1)

        def work(cursor: Any) -> dict[str, Any]:
            accounts = self._accounts_with_lines(cursor)
            by_value = self._profit_loss_by_dimension(cursor, start, end, accounts, split)
            if scope == "year":
                for code, (debit, credit) in self._opening_ytd(cursor, start.year).items():
                    if accounts[code]["root_type"] == "profit_loss":
                        self._add_pl(by_value.setdefault("", {key: ZERO for key in AMOUNT_KEYS}),
                                     accounts[code], debit, credit)
            values = sorted(v for v in by_value if v) + ([""] if "" in by_value else [])
            columns = [{"key": value, "label": value or "未指定"} for value in values]
            per_column = {value: self._profit_loss_lines(by_value[value])[0] for value in values}
            total_amounts = {key: sum((by_value[v][key] for v in values), ZERO) for key in AMOUNT_KEYS}
            total_lines, total_profit = self._profit_loss_lines(total_amounts)
            rows = []
            for index, line in enumerate(total_lines):
                rows.append({"key": line["key"], "label": line["label"], "subtotal": bool(line.get("subtotal")),
                             "values": {value: _text(per_column[value][index]["amount"]) for value in values},
                             "total": _text(line["amount"])})
            return {"month": month, "split": split, "scope": scope, "start_date": start.isoformat(), "end_date": end.isoformat(),
                    "columns": columns, "rows": rows, "net_profit": _text(total_profit)}

        return self._read(work)

    # ---------- balance sheet ----------
    def balance_sheet(self, month: Any) -> dict[str, Any]:
        month = parse_month(month)
        _, end = month_bounds(month)

        def work(cursor: Any) -> dict[str, Any]:
            accounts = self._accounts_with_lines(cursor)
            amounts: dict[str, Decimal] = {key: ZERO for key, _ in (*BS_ASSET_LINES, *BS_LIABILITY_LINES, *BS_EQUITY_LINES)}
            unclosed_profit = ZERO
            for code, (debit, credit) in self._movements(cursor, None, end, exclude_closing=False).items():
                account = accounts[code]
                net = debit - credit
                root = account["root_type"]
                if root == "profit_loss":
                    unclosed_profit -= net
                    continue
                line = account["top_line"] if accounts[account["top_code"]]["statement"] == "balance_sheet" else None
                if root in ("asset", "cost"):
                    amounts[line if line in dict(BS_ASSET_LINES) else "other_assets"] += net
                elif root == "liability":
                    amounts[line if line in dict(BS_LIABILITY_LINES) else "other_liabilities"] -= net
                else:
                    amounts[line if line in dict(BS_EQUITY_LINES) else "other_equity"] -= net
            amounts["retained_earnings"] += unclosed_profit

            def section(lines: tuple[tuple[str, str], ...]) -> tuple[list[dict[str, str]], Decimal]:
                return [{"key": key, "label": label, "amount": _text(amounts[key])} for key, label in lines], sum((amounts[k] for k, _ in lines), ZERO)

            assets, total_assets = section(BS_ASSET_LINES)
            liabilities, total_liabilities = section(BS_LIABILITY_LINES)
            equity, total_equity = section(BS_EQUITY_LINES)
            return {"month": month, "as_of": end.isoformat(), "assets": assets, "liabilities": liabilities, "equity": equity,
                    "total_assets": _text(total_assets), "total_liabilities": _text(total_liabilities), "total_equity": _text(total_equity),
                    "total_liabilities_and_equity": _text(total_liabilities + total_equity),
                    "unclosed_profit": _text(unclosed_profit), "balanced": total_assets == total_liabilities + total_equity}

        return self._read(work)

    def waybill_margin(self, *, start_date: Any, end_date: Any, filters=None, export=False) -> dict[str, Any]:
        start, end = parse_date(start_date, "开始日期"), parse_date(end_date, "结束日期")
        if end < start or (end - start).days >= 366:
            raise FinanceValidationError("日期范围无效（最多 366 天）。")
        filters = filters or {}
        page = str(filters.get("page") or "1")
        if not page.isdigit() or len(page) > 7 or int(page) < 1:
            raise FinanceValidationError("页码无效。")
        where = [
            "g.is_cancelled=0",
            "g.posting_date BETWEEN %s AND %s",
            "v.voucher_type NOT IN ('opening','closing')",
            "a.account_type IN ('income','cost')",
        ]
        params = [start, end]
        for key in ("site_code", "business_line", "party_id", "project_id"):
            val = str(filters.get(key) or "").strip()
            if not val:
                continue
            if key.endswith("_id"):
                if not val.isdigit() or len(val) > 18 or int(val) < 1:
                    raise FinanceValidationError("对象编号无效。")
            where.append(f"g.{key}=%s")
            params.append(val)
        source = (
            " FROM finance_gl_entries g JOIN finance_accounts a ON a.code=g.account_code JOIN finance_vouchers v ON v.id=g.voucher_id WHERE "
            + " AND ".join(where)
        )

        def totals(r, c):
            return {"revenue": _text(r), "cost": _text(c), "margin": _text(r - c)}

        def work(cursor):
            size = 100
            offset = (int(page) - 1) * size
            if filters.get("detail") == "1":
                no = filters.get("waybill") or ""
                cursor.execute(
                    "SELECT g.voucher_id,v.voucher_no,g.account_code,g.summary,g.debit,g.credit,g.posting_date"
                    + source
                    + " AND COALESCE(g.waybill_no,'')=%s ORDER BY g.posting_date,g.id LIMIT %s OFFSET %s",
                    (*params, no, size + 1, offset),
                )
                facts = fetchall(cursor)
                return {
                    "entries": [
                        {
                            **r,
                            "posting_date": str(r["posting_date"]),
                            "debit": _text(r["debit"]),
                            "credit": _text(r["credit"]),
                        }
                        for r in facts[:size]
                    ],
                    "more": len(facts) > size,
                }
            cursor.execute(
                "SELECT COALESCE(g.waybill_no,'') AS waybill_no,"
                " SUM(IF(a.account_type='income',g.credit-g.debit,0)) AS revenue,"
                " SUM(IF(a.account_type='cost',g.debit-g.credit,0)) AS cost,COUNT(*) AS n"
                + source
                + " GROUP BY COALESCE(g.waybill_no,'') ORDER BY COALESCE(g.waybill_no,'')",
                tuple(params),
            )
            output, rates = [], {}
            revenue = cost = missing_r = missing_c = ZERO
            count = missing = 0
            while True:
                batch = cursor.fetchmany(500)
                if not batch:
                    break
                for raw in batch:
                    row = row_dict(cursor, raw)
                    r, c = Decimal(row["revenue"]), Decimal(row["cost"])
                    if not row["waybill_no"]:
                        missing_r, missing_c, missing = r, c, int(row["n"])
                        continue
                    if export or offset <= count < offset + size:
                        if export and count >= 100000:
                            raise FinanceError("REPORT_TOO_LARGE", "导出超过十万票，请缩短期间。", http_status=422)
                        output.append({"waybill_no": row["waybill_no"], **totals(r, c)})
                        rates[row["waybill_no"]] = _text((r - c) * 100 / r) if r else None
                    revenue += r
                    cost += c
                    count += 1
            return {
                "start_date": str(start),
                "end_date": str(end),
                "rows": output,
                "rates": rates,
                "total_count": count,
                "page": int(page),
                "page_size": size,
                "totals": totals(revenue, cost),
                "unassigned": totals(missing_r, missing_c),
                "unassigned_count": missing,
                "coverage": totals(revenue + missing_r, cost + missing_c),
            }

        return self._read(work)

    # ---------- operating summary for AI / Feishu ----------
    def ledger_summary(self, *, start_date: dt.date, end_date: dt.date) -> dict[str, Any]:
        """Revenue, cost, expenses and profit of a date range, with the caveats a reader must see."""

        def work(cursor: Any) -> dict[str, Any]:
            accounts = self._accounts_with_lines(cursor)
            amounts = self._profit_loss_amounts(cursor, start_date, end_date, accounts)
            _, profit = self._profit_loss_lines(amounts)
            expense = amounts["taxes"] + amounts["selling_expense"] + amounts["admin_expense"] + amounts["finance_expense"] + amounts["non_operating_expense"]
            other_income = amounts["other_operating"] + amounts["non_operating_income"]
            cursor.execute(
                "SELECT COUNT(*) AS n FROM finance_vouchers WHERE status='submitted' AND voucher_type <> 'closing'"
                " AND posting_date BETWEEN %s AND %s", (start_date, end_date),
            )
            voucher_count = int(fetchone(cursor)["n"])
            settings = self._load_settings(cursor)
            cursor.execute(
                "SELECT COALESCE(SUM(debit - credit), 0) AS net FROM finance_gl_entries WHERE is_cancelled=0 AND account_code=%s"
                " AND posting_date <= %s", (settings["suspense_account"], end_date),
            )
            suspense = Decimal(fetchone(cursor)["net"])
            cursor.execute("SELECT MAX(period_month) AS m FROM finance_periods WHERE status='closed'")
            closed_through = fetchone(cursor)["m"]
            cursor.execute(
                "SELECT COUNT(*) AS n FROM boyi_waybills w WHERE w.open_date BETWEEN %s AND %s"
                " AND COALESCE(w.status, '') NOT IN ('cancelled', '已作废', '作废', '已取消', '取消')"
                " AND NOT EXISTS (SELECT 1 FROM finance_doc_postings p WHERE p.doc_type='boyi_waybill' AND p.doc_id=w.id"
                " AND p.status IN ('posted', 'zero'))", (start_date.isoformat(), end_date.isoformat()),
            )
            unconfirmed = int(fetchone(cursor)["n"])
            warnings = []
            if not settings["start_month"]:
                warnings.append("总账尚未设定启用月")
            if suspense:
                warnings.append(f"暂记科目还有 {abs(suspense):.2f} 元未分类")
            if unconfirmed:
                warnings.append(f"期间内有 {unconfirmed} 张博益开单尚未确认记账")
            end_month = f"{end_date:%Y-%m}"
            if not closed_through or closed_through < end_month:
                warnings.append("所查期间尚未全部封账，金额可能变动")
            return {"start_date": start_date.isoformat(), "end_date": end_date.isoformat(), "voucher_count": voucher_count,
                    "revenue": _text(amounts["revenue"]), "cost": _text(amounts["cost"]), "expense": _text(expense),
                    "other_income": _text(other_income), "profit": _text(profit), "closed_through": closed_through,
                    "warnings": warnings}

        return self._read(work)
