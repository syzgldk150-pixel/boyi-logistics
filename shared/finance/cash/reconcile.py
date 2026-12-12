"""日记账与银行对账单核对、生成日记账、余额调节表（财务第③期，2026-12-05 用户定）.

- 自动核对：对账单行与日记账分录方向、金额必须相同，日期相差不超过核对设置的天数（默认 3 天），
  设置要求时户名也须相同；同日、户名相同的优先；一对一。
- 手工核对：选若干对账单行和若干日记账分录，两边合计相等即可（一对多、多对多）。
- 对账单行没有对应日记账时，人勾选后“生成日记账”：按收支类型（按关键字预填，可改）生成日记账凭证并当即核对。
- 核对不改账；取消核对后两边回到未核对。已核对的日记账分录不能改、删、作废（总账在 _reverse_gl 里拦）。
- 余额调节表：对账单余额＋企业已收银行未收−企业已付银行未付 ＝ 日记账余额＋银行已收企业未收−银行已付企业未付。
  “未达”指截至调节日还没有核对、或核对的另一边在调节日之后的项目；对账单期初日期之前的日记账不参与。
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from shared.finance.cash.cod import cod_fields
from shared.finance.gl.period_sql import MOVEMENT
from shared.finance.db import fetchall, fetchone
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.gl.vouchers import amount_text
from shared.finance.cash.setup import category_view, suggest_category
from shared.finance.cash.statements import statement_line_view
from shared.finance.models import FinanceActor, month_of, optional_text, parse_account_code, parse_date, parse_request_id

ZERO = Decimal("0")
MAX_ITEMS = 500


def _ids(value: Any, label: str, *, allow_empty: bool = False) -> list[int]:
    if not isinstance(value, list) or len(value) > MAX_ITEMS or (not value and not allow_empty):
        raise FinanceValidationError(f"请选择{label}。")
    if not all(isinstance(item, int) and not isinstance(item, bool) and item > 0 for item in value):
        raise FinanceValidationError(f"{label}编号无效。")
    if len(set(value)) != len(value):
        raise FinanceValidationError(f"{label}有重复。")
    return sorted(value)


def _range(date_from: Any, date_to: Any) -> tuple[dt.date, dt.date]:
    start, end = parse_date(date_from, "开始日期"), parse_date(date_to, "结束日期")
    if end < start or (end - start).days > 366:
        raise FinanceValidationError("日期范围最多一年。")
    return start, end


def _proposals(lines, entries, settings):
    """Evaluate the entire candidate graph before reserving a single pair."""
    buckets = {}
    for entry in entries:
        if entry['reconciliation_id'] is None:
            buckets.setdefault(Decimal(entry['debit']) - Decimal(entry['credit']), []).append(entry)
    best, claims = {}, {}
    for line in lines:
        if line['reconciliation_id'] is not None:
            continue
        choices = []
        top = None
        for entry in buckets.get(Decimal(line['amount']), ()):
            gap = abs((entry['posting_date'] - line['business_date']).days)
            same = bool(line['counterparty']) and line['counterparty'] == entry['counterparty_name']
            if gap > settings['date_window_days'] or (settings['require_counterparty'] and not same):
                continue
            rank = (gap, not same)
            if top is None or rank < top:
                top, choices = rank, []
            if rank == top:
                choices.append(entry)
        if choices:
            best[line['id']] = choices
            for item in choices:
                claims[item['id']] = claims.get(item['id'], 0) + 1
    pairs, conflicts = {}, {}
    for line_id, choices in best.items():
        if len(choices) == 1 and claims[choices[0]['id']] == 1:
            pairs[line_id] = choices[0]
        else:
            conflicts[line_id] = {"line_id": line_id, "reason": "多个同等候选" if len(choices)>1 else "多笔流水争用同一分录",
                                  "candidates": [ReconcileMixin._entry_view(item) for item in choices]}
    return pairs, conflicts


class ReconcileMixin:
    # ---------- reads ----------
    @staticmethod
    def _entry_rows(cursor: Any, account_code: str, start: dt.date | None, end: dt.date, *, lock: str = "") -> list[dict[str, Any]]:
        """Active GL rows of one fund account (日记账 side) with their match, oldest first."""

        lower = " AND g.posting_date >= %s" if start else ""
        cursor.execute(
            "SELECT g.id, g.voucher_id, g.posting_date, g.debit, g.credit, g.summary, v.voucher_no, v.voucher_type,"
            " l.counterparty_name, c.name AS category_name,"
            " (SELECT i.reconciliation_id FROM finance_reconciliation_items i WHERE i.gl_entry_id=g.id AND i.is_active=1)"
            " AS reconciliation_id"
            " FROM finance_gl_entries g JOIN finance_vouchers v ON v.id=g.voucher_id"
            " LEFT JOIN finance_voucher_lines l ON l.id=g.voucher_line_id"
            " LEFT JOIN finance_cash_categories c ON c.id=l.cash_category_id"
            f" WHERE {MOVEMENT} AND g.account_code=%s AND g.is_cancelled=0 AND g.entry_kind='original'{lower} AND g.posting_date <= %s"
            f" ORDER BY g.posting_date, g.id {lock}",
            (account_code, *((start,) if start else ()), end),
        )
        return fetchall(cursor)

    @staticmethod
    def _entry_view(row: dict[str, Any]) -> dict[str, Any]:
        debit, credit = Decimal(row["debit"]), Decimal(row["credit"])
        return {"id": int(row["id"]), "voucher_id": int(row["voucher_id"]), "voucher_no": row["voucher_no"],
                "posting_date": row["posting_date"].isoformat(), "summary": row["summary"],
                "counterparty_name": row["counterparty_name"], "category_name": row["category_name"],
                "income": amount_text(debit) if debit else None, "expense": amount_text(credit) if credit else None,
                "amount": amount_text(debit - credit), "source": "journal" if row["voucher_type"] == "journal" else "voucher",
                "reconciliation_id": row["reconciliation_id"], "reconciled": row["reconciliation_id"] is not None}

    def reconcile_view(self, *, account_code: Any, date_from: Any, date_to: Any) -> dict[str, Any]:
        """Both sides of one fund account for the 核对 page, with a 收支类型 suggestion per unmatched statement line."""

        start, end = _range(date_from, date_to)

        def work(cursor: Any) -> dict[str, Any]:
            fund = self._fund_by_code(cursor, account_code)
            code = fund["account_code"]
            categories = [category_view(row) for row in self._category_rows(cursor)]
            statements = []
            settings = self._cash_settings(cursor)["settings"]
            window = dt.timedelta(days=settings["date_window_days"])
            lines = self._statement_rows(cursor, code, start, end)
            pool = self._entry_rows(cursor, code, start-window, end+window)
            _, conflicts = _proposals(lines, pool, settings)
            for row in lines:
                view = statement_line_view(row)
                view["conflict"] = conflicts.get(row["id"])
                if not view["reconciled"]:
                    direction = "in" if Decimal(row["amount"]) > 0 else "out"
                    hit = suggest_category(categories, direction, f"{row['item_l1']} {row['counterparty']}")
                    view["suggested_category_id"] = hit["id"] if hit else None
                statements.append(view)
            entries = [self._entry_view(row) for row in pool if start <= row["posting_date"] <= end]
            return {"account_code": code, "date_from": start.isoformat(), "date_to": end.isoformat(),
                    "statements": statements, "entries": entries, "settings": self._cash_settings(cursor)["settings"],
                    "counts": {"statements_open": sum(not s["reconciled"] for s in statements),
                               "entries_open": sum(not e["reconciled"] for e in entries)}}

        return self._read(work)

    # ---------- writes ----------
    @staticmethod
    def _insert_reconciliation(cursor: Any, code: str, method: str, amount: Decimal, line_ids: list[int], entry_ids: list[int],
                               actor: FinanceActor) -> int:
        cursor.execute("INSERT INTO finance_reconciliations (account_code, method, amount, created_by) VALUES (%s, %s, %s, %s)",
                       (code, method, format(amount, "f"), actor.label))
        recon_id = int(cursor.lastrowid)
        cursor.executemany(
            "INSERT INTO finance_reconciliation_items (reconciliation_id, statement_line_id, gl_entry_id) VALUES (%s, %s, %s)",
            [(recon_id, line_id, None) for line_id in line_ids] + [(recon_id, None, entry_id) for entry_id in entry_ids],
        )
        return recon_id

    def _locked_sides(self, cursor: Any, code: str, line_ids: list[int], entry_ids: list[int]) -> tuple[list[dict], list[dict]]:
        lines: list[dict[str, Any]] = []
        entries: list[dict[str, Any]] = []
        if line_ids:
            cursor.execute(
                "SELECT l.id, l.amount, l.is_active, l.business_date, s.fund_account,"
                " (SELECT COUNT(*) FROM finance_reconciliation_items i WHERE i.statement_line_id=l.id AND i.is_active=1) AS matched"
                f" FROM finance_source_lines l JOIN finance_sources s ON s.id=l.source_id WHERE l.id IN ({', '.join(['%s'] * len(line_ids))})"
                " FOR UPDATE", tuple(line_ids),
            )
            lines = fetchall(cursor)
            if len(lines) != len(line_ids) or any(r["fund_account"] != code or not r["is_active"] for r in lines):
                raise FinanceError("RECONCILE_ITEM_INVALID", "所选对账单行不存在、已失效或不属于这个资金账户，请刷新。")
        if entry_ids:
            cursor.execute(
                "SELECT g.id, g.debit, g.credit, g.account_code, g.is_cancelled, g.entry_kind, g.posting_date,"
                " (SELECT COUNT(*) FROM finance_reconciliation_items i WHERE i.gl_entry_id=g.id AND i.is_active=1) AS matched"
                f" FROM finance_gl_entries g JOIN finance_vouchers v ON v.id=g.voucher_id WHERE {MOVEMENT} AND g.id IN ({', '.join(['%s'] * len(entry_ids))}) FOR UPDATE", tuple(entry_ids),
            )
            entries = fetchall(cursor)
            if len(entries) != len(entry_ids) or any(
                    r["account_code"] != code or r["is_cancelled"] or r["entry_kind"] != "original" for r in entries):
                raise FinanceError("RECONCILE_ITEM_INVALID", "所选日记账不存在、已改动或不属于这个资金账户，请刷新。")
        if any(int(r["matched"]) for r in (*lines, *entries)):
            raise FinanceError("RECONCILE_ALREADY_MATCHED", "有项目已经核对过，请刷新后再选。")
        for period in sorted({month_of(r["business_date"]) for r in lines} | {month_of(r["posting_date"]) for r in entries}):
            self._lock_open_period(cursor, period)
        return lines, entries

    def manual_reconcile(self, account_code: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) - {"line_ids", "entry_ids"}:
            raise FinanceValidationError("核对内容无效。")
        line_ids = _ids(payload.get("line_ids"), "对账单行")
        entry_ids = _ids(payload.get("entry_ids"), "日记账")

        def work(cursor: Any) -> dict[str, Any]:
            code = self._fund_by_code(cursor, account_code)["account_code"]
            lines, entries = self._locked_sides(cursor, code, line_ids, entry_ids)
            statement_total = sum((Decimal(r["amount"]) for r in lines), ZERO)
            entry_total = sum((Decimal(r["debit"]) - Decimal(r["credit"]) for r in entries), ZERO)
            if statement_total != entry_total:
                raise FinanceError("RECONCILE_AMOUNT_MISMATCH",
                                   f"两边合计不相等：对账单 {statement_total:.2f}，日记账 {entry_total:.2f}。")
            if statement_total == 0:
                raise FinanceError("RECONCILE_AMOUNT_MISMATCH", "合计为 0，不能核对。")
            recon_id = self._insert_reconciliation(cursor, code, "manual", statement_total, line_ids, entry_ids, actor)
            return {"reconciliation_id": recon_id, "matched": 1}

        return self._write(request_id=request_id, action="reconcile.manual", target_type="fund_account", target_id=str(account_code),
                           payload={"line_ids": line_ids, "entry_ids": entry_ids}, actor=actor, work=work)

    def auto_reconcile(self, account_code: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) - {"date_from", "date_to"}:
            raise FinanceValidationError("智能核对内容无效。")
        start, end = _range(payload.get("date_from"), payload.get("date_to"))

        def work(cursor: Any) -> dict[str, Any]:
            code = self._fund_by_code(cursor, account_code, lock="FOR UPDATE")["account_code"]
            settings = self._cash_settings(cursor)["settings"]
            window = dt.timedelta(days=settings["date_window_days"])
            lines = [r for r in self._statement_rows(cursor, code, start, end, lock="FOR UPDATE") if r["reconciliation_id"] is None]
            entries = [r for r in self._entry_rows(cursor, code, start - window, end + window, lock="FOR UPDATE")
                       if r["reconciliation_id"] is None]
            pairs, conflicts = _proposals(lines, entries, settings)
            for line in lines:
                entry = pairs.get(line["id"])
                if entry:
                    self._locked_sides(cursor, code, [line["id"]], [entry["id"]])
                    self._insert_reconciliation(cursor, code, "auto", Decimal(line["amount"]), [line["id"]], [entry["id"]], actor)
            result = {"matched": len(pairs), "statements_left": len(lines) - len(pairs)}
            if conflicts:
                result["conflicts"] = list(conflicts.values())
            return result

        return self._write(request_id=request_id, action="reconcile.auto", target_type="fund_account", target_id=str(account_code),
                           payload={"date_from": start.isoformat(), "date_to": end.isoformat()}, actor=actor, work=work)

    def cancel_reconciliations(self, account_code: Any, payload: dict[str, Any], *, request_id: Any,
                               actor: FinanceActor) -> dict[str, Any]:
        """Undo matches, chosen by reconciliation id or by any matched statement line / GL entry."""

        if not isinstance(payload, dict) or set(payload) - {"line_ids", "entry_ids"}:
            raise FinanceValidationError("取消核对内容无效。")
        line_ids = _ids(payload.get("line_ids", []), "对账单行", allow_empty=True)
        entry_ids = _ids(payload.get("entry_ids", []), "日记账", allow_empty=True)
        if not line_ids and not entry_ids:
            raise FinanceValidationError("请选择要取消核对的项目。")

        def work(cursor: Any) -> dict[str, Any]:
            code = self._fund_by_code(cursor, account_code)["account_code"]
            conditions, params = [], []
            if line_ids:
                conditions.append(f"i.statement_line_id IN ({', '.join(['%s'] * len(line_ids))})")
                params += line_ids
            if entry_ids:
                conditions.append(f"i.gl_entry_id IN ({', '.join(['%s'] * len(entry_ids))})")
                params += entry_ids
            cursor.execute(
                "SELECT DISTINCT r.id, r.account_code FROM finance_reconciliation_items i JOIN finance_reconciliations r"
                f" ON r.id=i.reconciliation_id WHERE i.is_active=1 AND ({' OR '.join(conditions)}) FOR UPDATE", tuple(params),
            )
            recons = fetchall(cursor)
            if not recons:
                raise FinanceError("RECONCILE_NOT_FOUND", "所选项目没有核对记录，请刷新。")
            if any(r["account_code"] != code for r in recons):
                raise FinanceError("RECONCILE_ITEM_INVALID", "所选核对不属于这个资金账户。")
            ids = [int(r["id"]) for r in recons]
            marks = ", ".join(["%s"] * len(ids))
            cursor.execute(f"SELECT l.business_date,g.posting_date FROM finance_reconciliation_items i"
                           " LEFT JOIN finance_source_lines l ON l.id=i.statement_line_id LEFT JOIN finance_gl_entries g ON g.id=i.gl_entry_id"
                           f" WHERE i.is_active=1 AND i.reconciliation_id IN ({marks})", tuple(ids))
            for period in sorted({month_of(r["business_date"] or r["posting_date"]) for r in fetchall(cursor)}):
                self._lock_open_period(cursor, period)
            cursor.execute(f"UPDATE finance_reconciliation_items SET is_active=0 WHERE reconciliation_id IN ({marks})", tuple(ids))
            cursor.execute(f"UPDATE finance_reconciliations SET status='cancelled', cancelled_by=%s, cancelled_at=CURRENT_TIMESTAMP(6)"
                           f" WHERE id IN ({marks})", (actor.label, *ids))
            return {"cancelled": len(ids)}

        return self._write(request_id=request_id, action="reconcile.cancel", target_type="fund_account", target_id=str(account_code),
                           payload={"line_ids": line_ids, "entry_ids": entry_ids}, actor=actor, work=work)

    def generate_journals(self, account_code: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """对账单行 → 日记账（每行一张 journal 凭证）并当即核对；全部成功或全部不做。"""

        items = (payload or {}).get("items") if isinstance(payload, dict) and set(payload) <= {"items"} else None
        if not isinstance(items, list) or not items or len(items) > 200:
            raise FinanceValidationError("请选择要生成日记账的对账单行（一次最多 200 行）。")
        allowed = {"line_id", "category_id", "summary", "counterparty_name", "transfer_account", "party_id", "waybill_no", "cod_channel", "trade_ref"}
        for item in items:
            if not isinstance(item, dict) or set(item) - allowed or not isinstance(item.get("line_id"), int):
                raise FinanceValidationError("生成日记账的内容无效。")
        line_ids = _ids([item["line_id"] for item in items], "对账单行")
        request = parse_request_id(request_id)

        def work(cursor: Any) -> dict[str, Any]:
            code = self._fund_by_code(cursor, account_code)["account_code"]
            self._locked_sides(cursor, code, line_ids, [])
            cursor.execute(f"SELECT id, business_date, amount, item_l1, counterparty, reference FROM finance_source_lines"
                           f" WHERE id IN ({', '.join(['%s'] * len(line_ids))})", tuple(line_ids))
            lines = {int(row["id"]): row for row in fetchall(cursor)}
            created = []
            for item in items:
                line = lines[item["line_id"]]
                amount = Decimal(line["amount"])
                summary = optional_text(item.get("summary"), "摘要", 255) or line["item_l1"] or line["reference"] or "银行对账单"
                counterparty = item.get("counterparty_name", line["counterparty"] or None)
                entry = {**cod_fields(item), "account_code": code, "posting_date": line["business_date"], "period_month": month_of(line["business_date"]),
                         "summary": summary, "direction": "in" if amount > 0 else "out", "amount": abs(amount),
                         "category_id": item.get("category_id"), "party_id": item.get("party_id"),
                         "counterparty_name": optional_text(counterparty, "对方户名", 255),
                         "transfer_account": parse_account_code(item["transfer_account"]) if item.get("transfer_account") else None}
                party = entry["party_id"]
                if party is not None and (isinstance(party, bool) or not isinstance(party, int) or party < 1):
                    raise FinanceValidationError("往来单位无效。")
                if isinstance(entry["category_id"], bool) or not isinstance(entry["category_id"], int):
                    raise FinanceValidationError(f"{line['business_date']} {summary}：请选择收支类型。", code="JOURNAL_CATEGORY_REQUIRED")
                sub_request = str(uuid.uuid5(uuid.UUID(request), f"line:{line['id']}"))
                try:
                    voucher = self._create_journal_in_tx(cursor, entry, sub_request, actor, ref_type="statement_line",
                                                         ref_id=str(line["id"]))
                except FinanceError as exc:
                    raise FinanceError(exc.code, f"{line['business_date']} {summary}：{exc.message}", details=exc.details,
                                       http_status=exc.http_status) from None
                cursor.execute("SELECT id FROM finance_gl_entries WHERE voucher_id=%s AND account_code=%s AND entry_kind='original'"
                               " AND is_cancelled=0", (voucher["id"], code))
                fund_rows = fetchall(cursor)
                if len(fund_rows) != 1:
                    raise FinanceError("GL_READBACK_MISMATCH", "生成的日记账读回不一致，已撤销。", http_status=500)
                self._insert_reconciliation(cursor, code, "generated", amount, [int(line["id"])], [int(fund_rows[0]["id"])], actor)
                created.append({"line_id": int(line["id"]), "voucher_id": int(voucher["id"]), "voucher_no": voucher["voucher_no"]})
            return {"created": created}

        return self._write(request_id=request, action="statement.generate_journal", target_type="fund_account",
                           target_id=str(account_code), payload=payload, actor=actor, work=work)

    # ---------- 余额调节表 ----------
    def balance_reconciliation(self, *, account_code: Any, as_of: Any) -> dict[str, Any]:
        end = parse_date(as_of, "调节日期")

        def work(cursor: Any) -> dict[str, Any]:
            fund = self._fund_by_code(cursor, account_code)
            code = fund["account_code"]
            opening_date = fund["statement_opening_date"]
            book = self._gl_balance_before(cursor, code, end + dt.timedelta(days=1))
            lines = self._statement_rows(cursor, code, opening_date or dt.date(1900, 1, 1), end)
            if opening_date is not None:
                bank = Decimal(fund["statement_opening_balance"]) + sum((Decimal(r["amount"]) for r in lines), ZERO)
                bank_basis = "opening"
            else:
                last = next((r for r in reversed(lines) if r["balance_after"] is not None), None)
                bank = Decimal(last["balance_after"]) if last else None
                bank_basis = "last_balance" if last else "unknown"
            entries = self._entry_rows(cursor, code, opening_date, end)
            other_side_after = self._matched_after(cursor, [int(r["reconciliation_id"]) for r in (*lines, *entries)
                                                            if r["reconciliation_id"] is not None], end)

            def outstanding(row: dict[str, Any]) -> bool:
                return row["reconciliation_id"] is None or int(row["reconciliation_id"]) in other_side_after

            book_in = [r for r in entries if outstanding(r) and Decimal(r["debit"]) > 0]
            book_out = [r for r in entries if outstanding(r) and Decimal(r["credit"]) > 0]
            bank_in = [r for r in lines if outstanding(r) and Decimal(r["amount"]) > 0]
            bank_out = [r for r in lines if outstanding(r) and Decimal(r["amount"]) < 0]
            sum_book_in = sum((Decimal(r["debit"]) for r in book_in), ZERO)
            sum_book_out = sum((Decimal(r["credit"]) for r in book_out), ZERO)
            sum_bank_in = sum((Decimal(r["amount"]) for r in bank_in), ZERO)
            sum_bank_out = -sum((Decimal(r["amount"]) for r in bank_out), ZERO)
            adjusted_bank = None if bank is None else bank + sum_book_in - sum_book_out
            adjusted_book = book + sum_bank_in - sum_bank_out
            return {
                "account_code": code, "display_name": fund["display_name"], "as_of": end.isoformat(),
                "statement_opening_date": opening_date.isoformat() if opening_date else None, "bank_basis": bank_basis,
                "bank_balance": amount_text(bank), "book_balance": amount_text(book),
                "book_in_bank_not": {"total": amount_text(sum_book_in), "rows": [self._entry_view(r) for r in book_in]},
                "book_out_bank_not": {"total": amount_text(sum_book_out), "rows": [self._entry_view(r) for r in book_out]},
                "bank_in_book_not": {"total": amount_text(sum_bank_in), "rows": [statement_line_view(r) for r in bank_in]},
                "bank_out_book_not": {"total": amount_text(sum_bank_out), "rows": [statement_line_view(r) for r in bank_out]},
                "adjusted_bank": amount_text(adjusted_bank), "adjusted_book": amount_text(adjusted_book),
                "balanced": adjusted_bank is not None and adjusted_bank == adjusted_book,
                "difference": None if adjusted_bank is None else amount_text(adjusted_bank - adjusted_book),
            }

        return self._read(work)

    @staticmethod
    def _matched_after(cursor: Any, recon_ids: list[int], end: dt.date) -> set[int]:
        """Reconciliations whose statement or 日记账 side has an item dated after ``end``."""

        if not recon_ids:
            return set()
        ids = sorted(set(recon_ids))
        found: set[int] = set()
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ", ".join(["%s"] * len(chunk))
            cursor.execute(
                "SELECT i.reconciliation_id FROM finance_reconciliation_items i"
                " LEFT JOIN finance_source_lines l ON l.id=i.statement_line_id LEFT JOIN finance_gl_entries g ON g.id=i.gl_entry_id"
                f" WHERE i.is_active=1 AND i.reconciliation_id IN ({marks}) AND COALESCE(l.business_date, g.posting_date) > %s",
                (*chunk, end),
            )
            found.update(int(row["reconciliation_id"]) for row in fetchall(cursor))
        return found

    @staticmethod
    def _unreconciled_counts(cursor: Any, end: dt.date) -> tuple[int, int]:
        """For the close check: unmatched statement lines, and unmatched 日记账 of accounts that have statements."""

        cursor.execute(
            "SELECT COUNT(*) AS n FROM finance_source_lines l JOIN finance_sources s ON s.id=l.source_id"
            " JOIN finance_fund_accounts f ON f.account_code=s.fund_account AND f.is_enabled=1"
            " WHERE l.is_active=1 AND l.business_date <= %s"
            " AND NOT EXISTS (SELECT 1 FROM finance_reconciliation_items i WHERE i.statement_line_id=l.id AND i.is_active=1)",
            (end,),
        )
        statements = int(fetchone(cursor)["n"])
        cursor.execute(
            "SELECT COUNT(*) AS n FROM finance_gl_entries g JOIN finance_fund_accounts f ON f.account_code=g.account_code"
            " AND f.is_enabled=1"
            " JOIN finance_vouchers v ON v.id=g.voucher_id"
            f" WHERE {MOVEMENT} AND g.is_cancelled=0 AND g.entry_kind='original' AND g.posting_date <= %s"
            " AND g.posting_date >= COALESCE(f.statement_opening_date, '1900-01-01')"
            " AND (f.statement_opening_date IS NOT NULL OR EXISTS (SELECT 1 FROM finance_source_lines l JOIN finance_sources s"
            "      ON s.id=l.source_id WHERE s.fund_account=f.account_code AND l.is_active=1))"
            " AND NOT EXISTS (SELECT 1 FROM finance_reconciliation_items i WHERE i.gl_entry_id=g.id AND i.is_active=1)",
            (end,),
        )
        return statements, int(fetchone(cursor)["n"])
