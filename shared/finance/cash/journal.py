"""日记账（财务第③期，2026-12-05 用户定“录日记账即生成凭证”）.

日记账就是总账里一个资金科目的明细：列出该科目的全部有效分录（日记账生成的、手工凭证里的都算），
带月初余额和逐笔余额。在日记账录一笔＝按收支类型当即生成一张 journal 凭证（两行：资金科目一行、
对方科目一行；内部转账的对方是另一资金账户），保存即记账、等待审核，与手工凭证同一记账通道。

- 收入记资金科目借方，支出记贷方；金额必须大于 0。
- 日记账生成的凭证只能在日记账里改；已审核或已与银行对账单核对的不能改、不能删（先取消审核或核对）。
- 手工凭证里的资金分录在日记账里只读显示，来源标为“凭证”。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from shared.finance.cash.cod import cod_fields, record_cod
from shared.finance.gl.period_sql import MOVEMENT
from shared.finance.db import fetchall, fetchone
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.gl.vouchers import amount_text
from shared.finance.models import (
    FinanceActor,
    expected_revision,
    month_bounds,
    month_of,
    optional_text,
    parse_account_code,
    parse_amount,
    parse_date,
    parse_month,
    parse_request_id,
)

_JOURNAL_FIELDS = {"account_code", "posting_date", "summary", "direction", "amount", "category_id", "counterparty_name",
                   "transfer_account", "party_id", "expected_revision", "waybill_no", "cod_channel", "trade_ref"}
MAX_JOURNAL_ROWS = 2000


def parse_journal(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) - _JOURNAL_FIELDS:
        raise FinanceValidationError("日记账内容无效。")
    direction = payload.get("direction")
    if direction not in ("in", "out"):
        raise FinanceValidationError("请选择收入或支出。", code="JOURNAL_DIRECTION_REQUIRED")
    amount = parse_amount(payload.get("amount"), "金额")
    if amount <= 0:
        raise FinanceValidationError("金额必须大于 0。", code="JOURNAL_AMOUNT_REQUIRED")
    summary = optional_text(payload.get("summary"), "摘要", 255)
    if not summary:
        raise FinanceValidationError("请填写摘要。", code="JOURNAL_SUMMARY_REQUIRED")
    category_id = payload.get("category_id")
    if isinstance(category_id, bool) or not isinstance(category_id, int) or category_id < 1:
        raise FinanceValidationError("请选择收支类型。", code="JOURNAL_CATEGORY_REQUIRED")
    party_id = payload.get("party_id")
    if party_id is not None and (isinstance(party_id, bool) or not isinstance(party_id, int) or party_id < 1):
        raise FinanceValidationError("往来单位无效。")
    posting_date = parse_date(payload.get("posting_date"), "日期")
    transfer = payload.get("transfer_account")
    return {**cod_fields(payload), "account_code": parse_account_code(payload.get("account_code")), "posting_date": posting_date,
            "period_month": month_of(posting_date), "summary": summary, "direction": direction, "amount": amount,
            "category_id": category_id, "counterparty_name": optional_text(payload.get("counterparty_name"), "对方户名", 255),
            "transfer_account": parse_account_code(transfer) if transfer else None, "party_id": party_id}


class JournalMixin:
    def _journal_voucher(self, cursor: Any, entry: dict[str, Any]) -> dict[str, Any]:
        """Check the entry against the fund accounts and categories; return a voucher dict for the shared posting path."""

        cursor.execute("SELECT account_code, display_name, is_enabled FROM finance_fund_accounts WHERE account_code=%s FOR SHARE",
                       (entry["account_code"],))
        fund = fetchone(cursor)
        if fund is None or not fund["is_enabled"]:
            raise FinanceValidationError("请选择已启用的资金账户。", code="FUND_ACCOUNT_NOT_FOUND")
        cursor.execute("SELECT id, name, direction, counter_account, is_transfer, is_active FROM finance_cash_categories"
                       " WHERE id=%s FOR SHARE", (entry["category_id"],))
        category = fetchone(cursor)
        if category is None or not category["is_active"]:
            raise FinanceValidationError("收支类型不存在或已停用。", code="CATEGORY_NOT_FOUND")
        if category["direction"] != entry["direction"]:
            raise FinanceValidationError(f"“{category['name']}”是{'收入' if category['direction'] == 'in' else '支出'}类型，与所填方向不符。",
                                         code="CATEGORY_DIRECTION_MISMATCH")
        if category["is_transfer"]:
            other = entry["transfer_account"]
            if not other or other == entry["account_code"]:
                raise FinanceValidationError("内部转账请选择另一个资金账户。", code="TRANSFER_ACCOUNT_REQUIRED")
            cursor.execute("SELECT is_enabled FROM finance_fund_accounts WHERE account_code=%s FOR SHARE", (other,))
            row = fetchone(cursor)
            if row is None or not row["is_enabled"]:
                raise FinanceValidationError("转账的另一方必须是已启用的资金账户。", code="TRANSFER_ACCOUNT_REQUIRED")
            counter = other
        else:
            if entry["transfer_account"]:
                raise FinanceValidationError("只有内部转账类型可以选另一个资金账户。")
            counter = category["counter_account"]
        amount = entry["amount"]
        fund_debit, fund_credit = (amount, Decimal("0")) if entry["direction"] == "in" else (Decimal("0"), amount)
        common = {"summary": entry["summary"], "site_code": None, "source_id": None, "business_line": None, "fee_level": None,
                  "waybill_no": entry.get("waybill_no"), "cash_category_id": int(category["id"]), "counterparty_name": entry["counterparty_name"]}
        lines = [
            {**common, "line_no": 1, "account_code": entry["account_code"], "debit": fund_debit, "credit": fund_credit,
             "party_id": None},
            {**common, "line_no": 2, "account_code": counter, "debit": fund_credit, "credit": fund_debit,
             "party_id": None if category["is_transfer"] else entry["party_id"]},
        ]
        return {"voucher_type": "journal", "posting_date": entry["posting_date"], "period_month": entry["period_month"],
                "summary": entry["summary"], "attachment_count": 0, "lines": lines, "post": True}

    def _create_journal_in_tx(self, cursor: Any, entry: dict[str, Any], request_id: str, actor: FinanceActor,
                              *, ref_type: str | None = None, ref_id: str | None = None) -> dict[str, Any]:
        voucher = self._journal_voucher(cursor, entry)
        self._require_not_before_start(cursor, voucher)
        self._require_known_accounts(cursor, voucher)
        voucher_id = self._insert_draft(cursor, voucher, request_id, actor, ref_type=ref_type, ref_id=ref_id)
        result = self._submit_in_tx(cursor, voucher_id, actor)
        record_cod(cursor, voucher_id, entry)
        return result

    def create_journal(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        entry = parse_journal(payload)
        if "expected_revision" in payload:
            raise FinanceValidationError("新建日记账不应携带版本号。")
        comparable = {**entry, "posting_date": entry["posting_date"].isoformat(), "amount": format(entry["amount"], "f")}

        def work(cursor: Any) -> dict[str, Any]:
            return self._create_journal_in_tx(cursor, entry, request_id_value, actor)

        request_id_value = parse_request_id(request_id)
        return self._write(request_id=request_id_value, action="journal.create", target_type="voucher", target_id="new",
                           payload=comparable, actor=actor, work=work)

    def update_journal(self, voucher_id: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        voucher_id = int(voucher_id)
        revision = expected_revision(payload.get("expected_revision") if isinstance(payload, dict) else None)
        entry = parse_journal(payload)
        comparable = {**entry, "posting_date": entry["posting_date"].isoformat(), "amount": format(entry["amount"], "f"),
                      "expected_revision": revision}

        def work(cursor: Any) -> dict[str, Any]:
            self._load_settings(cursor, lock="FOR SHARE")
            current = self._voucher_row(cursor, voucher_id, lock="FOR UPDATE")
            if current["voucher_type"] != "journal":
                raise FinanceError("NOT_JOURNAL", "这笔不是日记账生成的凭证，请在凭证页修改。")
            if int(current["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "这笔日记账已被他人修改，请刷新后重试。")
            if current["status"] != "submitted":
                raise FinanceError("VOUCHER_NOT_EDITABLE", "这笔日记账已作废或删除。")
            if current.get("reviewed_at"):
                raise FinanceError("VOUCHER_REVIEWED", "凭证已审核，请先取消审核再修改。")
            voucher = self._journal_voucher(cursor, entry)
            self._require_not_before_start(cursor, voucher)
            self._require_known_accounts(cursor, voucher)
            self._replace_lines(cursor, current, voucher, actor)
            record_cod(cursor, voucher_id, entry)
            return self._full_voucher(cursor, voucher_id)

        return self._write(request_id=request_id, action="journal.update", target_type="voucher", target_id=voucher_id,
                           payload=comparable, actor=actor, work=work)

    # ---------- reads ----------
    def list_journal(self, *, account_code: Any, month: Any = None, date_from: Any = None, date_to: Any = None,
                     query: Any = None) -> dict[str, Any]:
        code = parse_account_code(account_code)
        if month:
            start, end = month_bounds(parse_month(month))
        else:
            start, end = parse_date(date_from, "开始日期"), parse_date(date_to, "结束日期")
            if end < start or (end - start).days > 366:
                raise FinanceValidationError("日期范围最多一年。")
        text = optional_text(query, "关键字", 64)

        def work(cursor: Any) -> dict[str, Any]:
            fund = self._fund_by_code(cursor, code)
            opening = self._gl_balance_before(cursor, code, start, opening=True)
            cursor.execute(
                "SELECT g.id AS entry_id, g.voucher_id, g.posting_date, g.debit, g.credit, g.summary, g.party_id, p.name AS party_name,"
                " v.voucher_no, v.voucher_type, v.status, v.reviewed_at, v.revision, v.created_by,"
                " l.cash_category_id, l.counterparty_name, c.name AS category_name, c.is_transfer,"
                " (SELECT i.reconciliation_id FROM finance_reconciliation_items i WHERE i.gl_entry_id=g.id AND i.is_active=1) AS reconciliation_id"
                " FROM finance_gl_entries g JOIN finance_vouchers v ON v.id=g.voucher_id"
                " LEFT JOIN finance_voucher_lines l ON l.id=g.voucher_line_id"
                " LEFT JOIN finance_cash_categories c ON c.id=l.cash_category_id"
                " LEFT JOIN finance_parties p ON p.id=g.party_id"
                f" WHERE {MOVEMENT} AND g.account_code=%s AND g.is_cancelled=0 AND g.posting_date BETWEEN %s AND %s"
                " ORDER BY g.posting_date, g.id LIMIT %s",
                (code, start, end, MAX_JOURNAL_ROWS + 1),
            )
            rows = fetchall(cursor)
            truncated = len(rows) > MAX_JOURNAL_ROWS
            rows = rows[:MAX_JOURNAL_ROWS]
            counter = self._journal_counters(cursor, [int(row["voucher_id"]) for row in rows], code)
            balance = opening
            income = expense = Decimal("0")
            out = []
            for row in rows:
                debit, credit = Decimal(row["debit"]), Decimal(row["credit"])
                balance += debit - credit
                income += debit
                expense += credit
                is_journal = row["voucher_type"] == "journal"
                locked = bool(row["reviewed_at"]) or row["reconciliation_id"] is not None
                view = {
                    "entry_id": int(row["entry_id"]), "voucher_id": int(row["voucher_id"]), "voucher_no": row["voucher_no"],
                    "posting_date": row["posting_date"].isoformat(), "summary": row["summary"],
                    "category_id": row["cash_category_id"], "category_name": row["category_name"],
                    "counterparty_name": row["counterparty_name"], "party_id": row["party_id"], "party_name": row["party_name"],
                    "income": amount_text(debit) if debit else None, "expense": amount_text(credit) if credit else None,
                    "balance": amount_text(balance), "source": "journal" if is_journal else "voucher",
                    "reviewed": bool(row["reviewed_at"]), "reconciled": row["reconciliation_id"] is not None,
                    "counter_account": counter.get(int(row["voucher_id"])), "created_by": row["created_by"],
                    "revision": int(row["revision"]), "editable": is_journal and row["status"] == "submitted" and not locked,
                }
                if text and text not in " ".join(str(view.get(k) or "") for k in ("summary", "counterparty_name", "category_name",
                                                                                   "voucher_no", "party_name")):
                    continue
                out.append(view)
            return {"account": fund_view_short(fund), "date_from": start.isoformat(), "date_to": end.isoformat(),
                    "opening_balance": amount_text(opening), "income": amount_text(income), "expense": amount_text(expense),
                    "closing_balance": amount_text(balance), "rows": out, "truncated": truncated}

        return self._read(work)

    @staticmethod
    def _journal_counters(cursor: Any, voucher_ids: list[int], account_code: str) -> dict[int, dict[str, Any]]:
        """For two-line vouchers, the other line's account (the 对方科目 / 转账对方 shown in 日记账)."""

        if not voucher_ids:
            return {}
        found: dict[int, list[dict[str, Any]]] = {}
        ids = sorted(set(voucher_ids))
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            cursor.execute(
                "SELECT l.voucher_id, l.account_code, a.name FROM finance_voucher_lines l JOIN finance_accounts a ON a.code=l.account_code"
                f" WHERE l.voucher_id IN ({', '.join(['%s'] * len(chunk))}) ORDER BY l.voucher_id, l.line_no", tuple(chunk),
            )
            for row in fetchall(cursor):
                found.setdefault(int(row["voucher_id"]), []).append(row)
        result = {}
        for voucher_id, lines in found.items():
            others = [line for line in lines if line["account_code"] != account_code]
            if len(lines) == 2 and len(others) == 1:
                result[voucher_id] = {"code": others[0]["account_code"], "name": others[0]["name"]}
        return result

    def get_journal(self, voucher_id: Any) -> dict[str, Any]:
        """The 日记账 form values of a journal voucher (for editing)."""

        voucher_id = int(voucher_id)

        def work(cursor: Any) -> dict[str, Any]:
            voucher = self._voucher_row(cursor, voucher_id)
            if voucher["voucher_type"] != "journal":
                raise FinanceNotFoundError("这笔不是日记账。", code="NOT_JOURNAL")
            cursor.execute("SELECT line_no, account_code, debit, credit, party_id, waybill_no, cash_category_id, counterparty_name"
                           " FROM finance_voucher_lines WHERE voucher_id=%s ORDER BY line_no", (voucher_id,))
            lines = fetchall(cursor)
            if len(lines) != 2:
                raise FinanceError("JOURNAL_SHAPE", "日记账凭证应为两行。", http_status=500)
            fund, other = lines
            cursor.execute("SELECT is_transfer FROM finance_cash_categories WHERE id=%s", (fund["cash_category_id"],))
            category = fetchone(cursor) or {"is_transfer": 0}
            cursor.execute("SELECT r.channel,r.trade_ref FROM finance_cod_refs r JOIN finance_gl_entries g ON r.entry_id=g.id"
                           " WHERE g.voucher_id=%s AND g.is_cancelled=0", (voucher_id,))
            cod = fetchone(cursor) or {}
            debit = Decimal(fund["debit"])
            return {"voucher_id": voucher_id, "voucher_no": voucher["voucher_no"], "revision": int(voucher["revision"]),
                    "account_code": fund["account_code"], "posting_date": voucher["posting_date"].isoformat(),
                    "summary": voucher["summary"], "direction": "in" if debit > 0 else "out",
                    "amount": amount_text(debit if debit > 0 else Decimal(fund["credit"])),
                    "category_id": fund["cash_category_id"], "counterparty_name": fund["counterparty_name"],
                    "transfer_account": other["account_code"] if category["is_transfer"] else None,
                    "waybill_no": other["waybill_no"], "cod_channel": cod.get("channel"), "trade_ref": cod.get("trade_ref"),
                    "party_id": other["party_id"], "reviewed": bool(voucher.get("reviewed_at")), "status": voucher["status"]}

        return self._read(work)


def fund_view_short(row: dict[str, Any]) -> dict[str, Any]:
    return {"account_code": row["account_code"], "display_name": row["display_name"], "kind": row["kind"],
            "bank_name": row["bank_name"], "account_no": row["account_no"]}
