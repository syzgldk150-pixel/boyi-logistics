"""辅助账簿（财务第⑥期，2026-12-10 用户对照好会计“辅助账簿”“多栏账”定）.

只读总账（``finance_gl_entries``，不含已作废的两边）：

- 辅助余额表：选一个类别（往来单位 / 网点 / 业务线 / 项目），每个对象×科目一行：期初、本期借贷、期末，可显示本年累计；
  可限定科目（含下级）；按对象小计、合计。
- 多辅助余额表：两个类别交叉，每个组合×科目一行，同样的列。
- 辅助明细账：一个对象逐笔列发生额与余额，带期初、本月合计、本年累计。
- 多栏账：一个上级科目，每个下级（或末级）科目一栏，按该栏科目的余额方向记正数。

网点、业务线没有档案，按分录里实际写过的文字分组，没填的归“未指定”。往来单位、项目按档案 ID 分组。
期末结转里的“结转损益”凭证（``voucher_type='closing'``）默认不算：不然损益类科目每月被结平成零；
不算时损益类科目的期初只从当年 1 月算起（等于按年结平）。起止月份须在同一年。
“未指定”只列出：科目要求填这一项，或这个科目在总账里填过这一项的。
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any, Mapping

from shared.finance.gl.period_sql import ACTIVITY, CARRY, MOVEMENT
from shared.finance.db import fetchall, fetchone
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.gl.balances import ZERO, _direction, _sides, _text
from shared.finance.models import month_bounds, parse_account_code, parse_month

CATEGORIES = {
    "party": ("往来单位", "g.party_id"),
    "site": ("网点", "NULLIF(g.site_code, '')"),
    "business_line": ("业务线", "NULLIF(g.business_line, '')"),
    "project": ("项目", "g.project_id"),
}
# The account flag that makes a category compulsory (下级科目跟着上级走).
_REQUIRED_FLAG = {"party": "requires_party", "site": "requires_site", "business_line": "requires_business_line",
                  "project": "requires_project"}
UNASSIGNED = "未指定"
MAX_DETAIL_ROWS = 5000
MAX_BALANCE_ROWS = 20000
_SIDE_KEYS = ("opening_debit", "opening_credit", "period_debit", "period_credit", "ytd_debit", "ytd_credit",
              "closing_debit", "closing_credit")


def query_aux_report(repository: Any, kind: str, params: Mapping[str, str]) -> dict[str, Any]:
    """Keep the on-screen query and the downloaded workbook on the same filters."""
    def q(name: str) -> str:
        return str(params.get(name) or "").strip()

    for flag in ("include_closing", "unassigned", "second_unassigned", "ytd"):
        if q(flag) not in ("", "0", "1"):
            raise FinanceValidationError(f"筛选参数 {flag} 只能是 0 或 1。")
    common = {"start_month": q("start"), "end_month": q("end") or None, "include_closing": q("include_closing") == "1"}
    if kind == "aux-balance":
        return repository.aux_balance(q("category"), account=q("account") or None, second=q("second") or None, **common)
    if kind == "aux-ledger":
        if bool(q("key")) == (q("unassigned") == "1"):
            raise FinanceValidationError("请选择一个辅助对象或“未指定”。", code="AUX_OBJECT_REQUIRED")
        if q("second") or q("second_key") or q("second_unassigned") == "1":
            if not q("second") or bool(q("second_key")) == (q("second_unassigned") == "1"):
                raise FinanceValidationError("请选择第二个辅助对象或“未指定”。")
            common.update(second=q("second"), second_key=q("second_key") or None)
        return repository.aux_ledger(q("category"), key=q("key") or None, account=q("account") or None, **common)
    if kind == "multi-column":
        return repository.multi_column_ledger(q("account"), columns=q("columns") or "children", **common)
    raise FinanceValidationError("辅助报表类型无效。")


def parse_category(value: Any) -> str:
    text = str(value or "").strip()
    if text not in CATEGORIES:
        raise FinanceValidationError("辅助类别应为往来单位、网点、业务线或项目。", code="AUX_CATEGORY_INVALID")
    return text


def _range(start_month: Any, end_month: Any) -> tuple[str, str, dt.date, dt.date, dt.date]:
    first = parse_month(start_month, "开始月份")
    last = parse_month(end_month or first, "结束月份")
    if last < first:
        raise FinanceValidationError("结束月份不能早于开始月份。")
    if first[:4] != last[:4]:
        raise FinanceValidationError("起止月份要在同一年。", code="AUX_RANGE_CROSSES_YEAR")
    start, _ = month_bounds(first)
    _, end = month_bounds(last)
    return first, last, start, end, dt.date(start.year, 1, 1)


def _optional_account(value: Any) -> str | None:
    text = str(value or "").strip()
    return parse_account_code(text) if text else None


def _key_text(value: Any) -> str | None:
    return None if value is None else str(value)


def object_key(category, key):
    if key is None or key == "":
        return None
    text = str(key).strip()
    if not text or len(text) > 64:
        raise FinanceValidationError("对象名称无效。")
    if category in ("party", "project"):
        if not text.isascii() or not text.isdigit() or len(text) > 19 or int(text) < 1:
            raise FinanceValidationError(f"{CATEGORIES[category][0]}无效。")
        text = str(int(text))
    return text


class AuxiliaryReportsMixin:
    # ---------- shared pieces ----------
    @staticmethod
    def _aux_accounts(cursor: Any) -> dict[str, dict[str, Any]]:
        cursor.execute("SELECT code, name, parent_code, root_type, normal_balance, is_group, requires_party, requires_site,"
                       " requires_business_line, requires_project FROM finance_accounts ORDER BY code")
        return {row["code"]: row for row in fetchall(cursor)}

    @staticmethod
    def _requires(accounts: dict[str, dict[str, Any]], code: str, category: str) -> bool:
        flag = _REQUIRED_FLAG[category]
        node = accounts.get(code)
        while node is not None:
            if node[flag]:
                return True
            node = accounts.get(node["parent_code"]) if node["parent_code"] else None
        return False

    @staticmethod
    def _aux_labels(cursor: Any, category: str, keys: set[str]) -> dict[str, str]:
        if category not in ("party", "project"):
            return {key: key for key in keys if key is not None}
        ids = sorted(int(key) for key in keys if key is not None)
        if not ids:
            return {}
        table = "finance_parties" if category == "party" else "finance_projects"
        label = "name" if category == "party" else "CONCAT(code, ' ', name)"
        cursor.execute(f"SELECT id, {label} AS label FROM {table} WHERE id IN ({', '.join(['%s'] * len(ids))})", tuple(ids))
        return {str(row["id"]): row["label"] for row in fetchall(cursor)}

    @staticmethod
    def _aux_scope(account: str | None, include_closing: bool) -> tuple[str, list[Any]]:
        condition, params = "g.is_cancelled=0", []
        if account:
            condition += " AND g.account_code LIKE %s"
            params.append(account + "%")
        if not include_closing:
            condition += " AND v.voucher_type <> 'closing'"
        return condition, params

    @staticmethod
    def _opening_case(include_closing: bool) -> str:
        """SQL condition for an entry counted in the opening balance (params: start, year_start when excluding closing)."""

        if include_closing:
            return CARRY
        return f"{CARRY} AND (a.root_type <> 'profit_loss' OR g.posting_date >= %s)"

    # ---------- 辅助余额表 / 多辅助余额表 ----------
    def aux_balance(self, category: Any, *, start_month: Any, end_month: Any = None, account: Any = None,
                    include_closing: bool = False, second: Any = None) -> dict[str, Any]:
        categories = [parse_category(category)]
        if second not in (None, ""):
            categories.append(parse_category(second))
            if categories[0] == categories[1]:
                raise FinanceValidationError("多辅助余额表要选两个不同的类别。")
        first, last, start, end, year_start = _range(start_month, end_month)
        account_code = _optional_account(account)

        def work(cursor: Any) -> dict[str, Any]:
            accounts = self._aux_accounts(cursor)
            if account_code and account_code not in accounts:
                raise FinanceNotFoundError(f"科目 {account_code} 不存在。", code="ACCOUNT_NOT_FOUND")
            condition, params = self._aux_scope(account_code, include_closing)
            keys = [CATEGORIES[name][1] for name in categories]
            opening = self._opening_case(include_closing)
            opening_params = [start] if include_closing else [start, year_start]
            select_keys = ", ".join(f"{expr} AS k{index}" for index, expr in enumerate(keys))
            cursor.execute(
                f"SELECT {select_keys}, g.account_code,"
                f" COALESCE(SUM(CASE WHEN {opening} THEN g.debit - g.credit END), 0) AS opening,"
                f" COALESCE(SUM(CASE WHEN {ACTIVITY} THEN g.debit END), 0) AS period_debit,"
                f" COALESCE(SUM(CASE WHEN {ACTIVITY} THEN g.credit END), 0) AS period_credit,"
                f" COALESCE(SUM(CASE WHEN {ACTIVITY} THEN g.debit END), 0) AS ytd_debit,"
                f" COALESCE(SUM(CASE WHEN {ACTIVITY} THEN g.credit END), 0) AS ytd_credit"
                " FROM finance_gl_entries g JOIN finance_accounts a ON a.code=g.account_code"
                " JOIN finance_vouchers v ON v.id=g.voucher_id"
                f" WHERE {condition} AND g.posting_date <= %s"
                f" GROUP BY {', '.join(f'k{index}' for index in range(len(keys)))}, g.account_code",
                (*opening_params, start, start, year_start, year_start, *params, end),
            )
            raw = fetchall(cursor)
            if len(raw) > MAX_BALANCE_ROWS:
                raise FinanceError("AUX_TOO_LARGE", "结果太多，请限定科目后再查。", http_status=422)
            # 有对象值的科目，或科目要求必填的，才列出“未指定”行。
            used = {(index, row["account_code"]) for row in raw for index in range(len(keys)) if row[f"k{index}"] is not None}
            labels = [self._aux_labels(cursor, name, {_key_text(row[f"k{index}"]) for row in raw})
                      for index, name in enumerate(categories)]
            rows = []
            for row in raw:
                code = row["account_code"]
                # 交叉表只要任一维度适用就保留，另一维为空时归入“未指定”。
                if not any((index, code) in used or self._requires(accounts, code, name)
                           for index, name in enumerate(categories)):
                    continue
                net_open = Decimal(row["opening"])
                debit, credit = Decimal(row["period_debit"]), Decimal(row["period_credit"])
                closing = net_open + debit - credit
                ytd_debit, ytd_credit = Decimal(row["ytd_debit"]), Decimal(row["ytd_credit"])
                if not any((net_open, debit, credit, closing, ytd_debit, ytd_credit)):
                    continue
                item: dict[str, Any] = {"account_code": code, "account_name": accounts[code]["name"]}
                for index in range(len(keys)):
                    key = _key_text(row[f"k{index}"])
                    item[f"key{index + 1}"] = key
                    item[f"label{index + 1}"] = UNASSIGNED if key is None else labels[index].get(key, key)
                item["opening_debit"], item["opening_credit"] = _sides(net_open)
                item["period_debit"], item["period_credit"] = _text(debit), _text(credit)
                item["ytd_debit"], item["ytd_credit"] = _text(ytd_debit), _text(ytd_credit)
                item["closing_debit"], item["closing_credit"] = _sides(closing)
                rows.append(item)

            def order(item: dict[str, Any]) -> tuple[Any, ...]:
                parts: list[Any] = []
                for index in range(len(keys)):
                    key = item[f"key{index + 1}"]
                    parts += [key is None, item[f"label{index + 1}"], key or ""]
                return (*parts, item["account_code"])

            rows.sort(key=order)
            subtotals: dict[tuple[Any, ...], dict[str, Decimal]] = {}
            samples = {}
            totals = {key: ZERO for key in _SIDE_KEYS}
            for item in rows:
                group_key = tuple(item[f"key{index + 1}"] for index in range(len(keys)))
                if group_key not in subtotals:
                    samples[group_key] = item
                    subtotals[group_key] = {key: ZERO for key in _SIDE_KEYS}
                group = subtotals[group_key]
                for key in _SIDE_KEYS:
                    group[key] += Decimal(item[key])
                    totals[key] += Decimal(item[key])
            groups = []
            for group_key, sums in subtotals.items():
                sample = samples[group_key]
                entry = {f"key{index + 1}": group_key[index] for index in range(len(keys))}
                entry.update({f"label{index + 1}": sample[f"label{index + 1}"] for index in range(len(keys))})
                entry.update({key: _text(value) for key, value in sums.items()})
                groups.append(entry)
            return {
                "categories": categories, "category_names": [CATEGORIES[name][0] for name in categories],
                "start_month": first, "end_month": last, "account": account_code,
                "account_name": accounts[account_code]["name"] if account_code else None,
                "include_closing": include_closing, "rows": rows, "subtotals": groups,
                "totals": {key: _text(value) for key, value in totals.items()},
            }

        return self._read(work)

    # ---------- 辅助明细账 ----------
    def aux_ledger(self, category: Any, *, key: Any, start_month: Any, end_month: Any = None, account: Any = None,
                   include_closing: bool = False, second=None, second_key=None) -> dict[str, Any]:
        """One object entry by entry. ``key`` is the party/project id or the site/业务线 text; ``None`` is 未指定."""

        category = parse_category(category)
        first, last, start, end, year_start = _range(start_month, end_month)
        account_code = _optional_account(account)
        key_value = object_key(category, key)
        pairs = [(category, key_value)]
        if second:
            second = parse_category(second)
            if second == category:
                raise FinanceValidationError("两个辅助类别不能相同。")
            second_key = object_key(second, second_key)
            pairs.append((second, second_key))

        def work(cursor: Any) -> dict[str, Any]:
            accounts = self._aux_accounts(cursor)
            if account_code and account_code not in accounts:
                raise FinanceNotFoundError(f"科目 {account_code} 不存在。", code="ACCOUNT_NOT_FOUND")
            condition, params = self._aux_scope(account_code, include_closing)
            for name, value in pairs:
                expr = CATEGORIES[name][1]
                if value is None:
                    condition += f" AND {expr} IS NULL"
                    if account_code is None:
                        raise FinanceValidationError("看“未指定”的明细请先选科目。", code="AUX_ACCOUNT_REQUIRED")
                else:
                    condition += f" AND {expr}=%s"
                    params.append(int(value) if name in ("party", "project") else value)
            opening_params = [start] if include_closing else [start, year_start]
            cursor.execute(
                "SELECT COALESCE(SUM(g.debit - g.credit), 0) AS net,"
                f" COALESCE(SUM(CASE WHEN {ACTIVITY} THEN g.debit END), 0) AS ytd_debit,"
                f" COALESCE(SUM(CASE WHEN {ACTIVITY} THEN g.credit END), 0) AS ytd_credit"
                " FROM finance_gl_entries g JOIN finance_accounts a ON a.code=g.account_code"
                f" JOIN finance_vouchers v ON v.id=g.voucher_id WHERE {condition} AND {self._opening_case(include_closing)}",
                (year_start, year_start, *params, *opening_params),
            )
            head = fetchone(cursor)
            opening = Decimal(head["net"])
            cursor.execute(
                "SELECT g.posting_date, g.voucher_id, v.voucher_no, g.account_code, a.name AS account_name, g.summary,"
                " g.debit, g.credit FROM finance_gl_entries g JOIN finance_accounts a ON a.code=g.account_code"
                f" JOIN finance_vouchers v ON v.id=g.voucher_id WHERE {condition} AND {MOVEMENT} AND g.posting_date BETWEEN %s AND %s"
                " ORDER BY g.posting_date, v.voucher_no, g.id LIMIT %s",
                (*params, start, end, MAX_DETAIL_ROWS + 1),
            )
            entries = fetchall(cursor)
            if len(entries) > MAX_DETAIL_ROWS:
                raise FinanceError("LEDGER_TOO_LARGE", f"明细超过 {MAX_DETAIL_ROWS} 行，请缩短期间或限定科目。", http_status=422)
            labels = []
            for name, value in pairs:
                label = UNASSIGNED if value is None else self._aux_labels(cursor, name, {value}).get(value)
                if label is None:
                    raise FinanceNotFoundError(f"{CATEGORIES[name][0]}不存在。", code="AUX_OBJECT_NOT_FOUND")
                labels.append(label)
            rows = _ledger_rows(entries, opening, Decimal(head["ytd_debit"]), Decimal(head["ytd_credit"]), first, last,
                                lambda entry: {"account_code": entry["account_code"], "account_name": entry["account_name"]})
            return {
                "category": category, "category_name": " × ".join(CATEGORIES[name][0] for name, _ in pairs),
                "key": key_value, "label": " × ".join(labels), "second": second, "second_key": second_key,
                "start_month": first, "end_month": last, "account": account_code,
                "account_name": accounts[account_code]["name"] if account_code else None,
                "include_closing": include_closing, "opening": {"direction": _direction(opening), "balance": _text(abs(opening))},
                "rows": rows,
            }

        return self._read(work)

    # ---------- 多栏账 ----------
    def multi_column_ledger(self, account: Any, *, start_month: Any, end_month: Any = None, columns: Any = "children",
                            include_closing: bool = False) -> dict[str, Any]:
        account_code = parse_account_code(account)
        first, last, start, end, year_start = _range(start_month, end_month)
        if columns not in ("children", "leaves"):
            raise FinanceValidationError("分栏方式应为下级科目或末级科目。")

        def work(cursor: Any) -> dict[str, Any]:
            accounts = self._aux_accounts(cursor)
            parent = accounts.get(account_code)
            if parent is None:
                raise FinanceNotFoundError(f"科目 {account_code} 不存在。", code="ACCOUNT_NOT_FOUND")
            if not parent["is_group"]:
                raise FinanceValidationError("多栏账请选有下级科目的上级科目。", code="ACCOUNT_NOT_GROUP")
            under = [code for code in accounts if code.startswith(account_code) and code != account_code]
            if columns == "children":
                column_codes = [code for code in under if accounts[code]["parent_code"] == account_code]
            else:
                column_codes = [code for code in under if not accounts[code]["is_group"]]
            # Longest prefix first, so an entry lands in its own column.
            lookup = sorted(column_codes, key=len, reverse=True)
            condition, params = self._aux_scope(account_code, include_closing)
            opening_params = [start] if include_closing else [start, year_start]
            cursor.execute(
                f"SELECT g.account_code, COALESCE(SUM(CASE WHEN {ACTIVITY} THEN g.debit ELSE 0 END), 0) AS ytd_debit,"
                f" COALESCE(SUM(CASE WHEN {ACTIVITY} THEN g.credit ELSE 0 END), 0) AS ytd_credit,"
                f" COALESCE(SUM(CASE WHEN {self._opening_case(include_closing)} THEN g.debit - g.credit END), 0) AS net"
                " FROM finance_gl_entries g JOIN finance_accounts a ON a.code=g.account_code"
                f" JOIN finance_vouchers v ON v.id=g.voucher_id WHERE {condition} AND {CARRY} GROUP BY g.account_code",
                (year_start, year_start, *opening_params, *params, start),
            )
            before = fetchall(cursor)
            opening = sum((Decimal(row["net"]) for row in before), ZERO)
            cursor.execute(
                "SELECT g.posting_date, g.voucher_id, v.voucher_no, g.account_code, a.name AS account_name, g.summary,"
                " g.debit, g.credit FROM finance_gl_entries g JOIN finance_accounts a ON a.code=g.account_code"
                f" JOIN finance_vouchers v ON v.id=g.voucher_id WHERE {condition} AND {MOVEMENT} AND g.posting_date BETWEEN %s AND %s"
                " ORDER BY g.posting_date, v.voucher_no, g.id LIMIT %s",
                (*params, start, end, MAX_DETAIL_ROWS + 1),
            )
            entries = fetchall(cursor)
            if len(entries) > MAX_DETAIL_ROWS:
                raise FinanceError("LEDGER_TOO_LARGE", f"明细超过 {MAX_DETAIL_ROWS} 行，请缩短期间。", http_status=422)

            def column_of(code: str) -> str | None:
                return next((column for column in lookup if code.startswith(column)), None)

            def amounts(code: str, debit: Decimal, credit: Decimal) -> dict[str, str]:
                column = column_of(code)
                if column is None:
                    return {}
                net = debit - credit if accounts[column]["normal_balance"] == "debit" else credit - debit
                return {column: _text(net)}

            ytd_before: dict[str, Decimal] = {}
            for row in before:
                column = column_of(row["account_code"])
                if column is not None:
                    value = Decimal(amounts(row["account_code"], Decimal(row["ytd_debit"]), Decimal(row["ytd_credit"]))[column])
                    ytd_before[column] = ytd_before.get(column, ZERO) + value
            rows = _ledger_rows(entries, opening, sum((Decimal(r["ytd_debit"]) for r in before), ZERO),
                                sum((Decimal(r["ytd_credit"]) for r in before), ZERO), first, last,
                                lambda entry: {"account_code": entry["account_code"], "account_name": entry["account_name"],
                                               "columns": amounts(entry["account_code"], Decimal(entry["debit"]),
                                                                  Decimal(entry["credit"]))},
                                column_base=ytd_before)
            return {
                "account": {"code": account_code, "name": parent["name"], "normal_balance": parent["normal_balance"]},
                "start_month": first, "end_month": last, "columns_mode": columns, "include_closing": include_closing,
                "columns": [{"code": code, "name": accounts[code]["name"], "normal_balance": accounts[code]["normal_balance"]}
                            for code in column_codes],
                "opening": {"direction": _direction(opening), "balance": _text(abs(opening))},
                "rows": rows,
            }

        return self._read(work)


def _ledger_rows(entries: list[dict[str, Any]], opening: Decimal, ytd_debit_before: Decimal, ytd_credit_before: Decimal,
                 first: str, last: str, extra: Any, *, column_base: dict[str, Decimal] | None = None) -> list[dict[str, Any]]:
    """Entries with a running balance, a 本月合计 and a 本年累计 row after every month of the range (empty months too)."""

    by_month: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_month.setdefault(entry["posting_date"].strftime("%Y-%m"), []).append(entry)
    rows: list[dict[str, Any]] = [{"kind": "opening", "posting_date": f"{first}-01", "summary": "期初余额",
                                   "direction": _direction(opening), "balance": _text(abs(opening))}]
    balance = opening
    ytd_debit, ytd_credit = ytd_debit_before, ytd_credit_before
    ytd_columns = dict(column_base or {})
    year, month = int(first[:4]), int(first[5:])
    while f"{year:04d}-{month:02d}" <= last:
        key = f"{year:04d}-{month:02d}"
        month_debit, month_credit = ZERO, ZERO
        month_columns: dict[str, Decimal] = {}
        for entry in by_month.get(key, []):
            debit, credit = Decimal(entry["debit"]), Decimal(entry["credit"])
            balance += debit - credit
            month_debit += debit
            month_credit += credit
            row = {"kind": "entry", "posting_date": entry["posting_date"].isoformat(), "voucher_id": int(entry["voucher_id"]),
                   "voucher_no": entry["voucher_no"], "summary": entry["summary"], "debit": _text(debit), "credit": _text(credit),
                   "direction": _direction(balance), "balance": _text(abs(balance)), **extra(entry)}
            for column, value in row.get("columns", {}).items():
                month_columns[column] = month_columns.get(column, ZERO) + Decimal(value)
            rows.append(row)
        ytd_debit += month_debit
        ytd_credit += month_credit
        for column, value in month_columns.items():
            ytd_columns[column] = ytd_columns.get(column, ZERO) + value
        _, month_end = month_bounds(key)
        common = {"posting_date": month_end.isoformat(), "direction": _direction(balance), "balance": _text(abs(balance))}
        month_row = {"kind": "month_total", "summary": "本月合计", "debit": _text(month_debit), "credit": _text(month_credit), **common}
        year_row = {"kind": "year_total", "summary": "本年累计", "debit": _text(ytd_debit), "credit": _text(ytd_credit), **common}
        if column_base is not None:
            month_row["columns"] = {column: _text(value) for column, value in month_columns.items()}
            year_row["columns"] = {column: _text(value) for column, value in ytd_columns.items()}
        rows += [month_row, year_row]
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return rows
