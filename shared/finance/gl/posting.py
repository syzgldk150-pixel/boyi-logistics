"""The only code path that writes ``finance_gl_entries``.

``submit_voucher`` and ``cancel_voucher`` each run in one transaction:
settings → voucher row lock → period lock → account checks → numbering →
GL insert → read-back. GL rows are only inserted; cancellation inserts the
mirror rows and flags both sides ``is_cancelled`` (ERPNext style), so every
report that filters ``is_cancelled=0`` sees neither side.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from shared.finance.db import fetchall, fetchone
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import VOUCHER_WORD, FinanceActor, expected_revision, optional_text

_GL_COPY_COLUMNS = (
    "account_code, debit, credit, summary, site_code, source_id, business_line, fee_level, waybill_no,"
    " party_id, project_id, source_line_id"
)
_GL_COPY_COUNT = len(_GL_COPY_COLUMNS.split(","))
# 财务第⑥期（2026-12-10）：科目的必填辅助项（下级科目跟着上级走），只检查之后保存的手工凭证。
AUX_REQUIREMENTS = (("requires_site", "site_code", "网点"), ("requires_business_line", "business_line", "业务线"),
                    ("requires_project", "project_id", "项目"))


def _required(accounts: dict[str, dict[str, Any]], account: dict[str, Any], flag: str) -> bool:
    """A requirement set on the account or on any of its parents (下级科目跟着上级走)."""

    node: dict[str, Any] | None = account
    while node is not None:
        if node[flag]:
            return True
        node = accounts.get(node["parent_code"]) if node["parent_code"] else None
    return False


class PostingMixin:
    @staticmethod
    def _lock_open_period(cursor: Any, period_month: str, *, exclusive: bool = False) -> None:
        cursor.execute("INSERT IGNORE INTO finance_periods (period_month) VALUES (%s)", (period_month,))
        lock = "FOR UPDATE" if exclusive else "FOR SHARE"
        cursor.execute(f"SELECT status FROM finance_periods WHERE period_month=%s {lock}", (period_month,))
        if fetchone(cursor)["status"] != "open":
            raise FinanceError("PERIOD_CLOSED", f"{period_month} 已封账，不能再记账。")

    @staticmethod
    def _next_voucher_no(cursor: Any, period_month: str) -> str:
        cursor.execute(
            "INSERT IGNORE INTO finance_voucher_sequences (word, period_month, last_no) VALUES (%s, %s, 0)",
            (VOUCHER_WORD, period_month),
        )
        cursor.execute(
            "SELECT last_no FROM finance_voucher_sequences WHERE word=%s AND period_month=%s FOR UPDATE",
            (VOUCHER_WORD, period_month),
        )
        number = int(fetchone(cursor)["last_no"]) + 1
        cursor.execute(
            "UPDATE finance_voucher_sequences SET last_no=%s WHERE word=%s AND period_month=%s",
            (number, VOUCHER_WORD, period_month),
        )
        return f"{VOUCHER_WORD}-{period_month}-{number:04d}"

    def _check_postable_accounts(self, cursor: Any, lines: list[dict[str, Any]], voucher: dict[str, Any]) -> None:
        check_aux = voucher["voucher_type"] == "manual" and not voucher["ref_type"]
        inactive = None
        # The used accounts and every ancestor (parents are code prefixes), read
        # with shared locks so a concurrent freeze or restructure serializes.
        needed = set()
        for code in {line["account_code"] for line in lines}:
            while len(code) >= 4:
                needed.add(code)
                code = code[:-2]
        cursor.execute(
            "SELECT code, name, parent_code, is_group, is_active, frozen, requires_party, requires_waybill,"
            " requires_site, requires_business_line, requires_project"
            f" FROM finance_accounts WHERE code IN ({', '.join(['%s'] * len(needed))}) FOR SHARE",
            tuple(sorted(needed)),
        )
        accounts = {row["code"]: row for row in fetchall(cursor)}
        for line in lines:
            code = line["account_code"]
            account = accounts.get(code)
            label = f"第 {line['line_no']} 行科目 {code}"
            if account is None:
                raise FinanceError("ACCOUNT_NOT_FOUND", f"{label} 不存在。")
            if account["is_group"]:
                raise FinanceError("ACCOUNT_NOT_LEAF", f"{label}（{account['name']}）有下级科目，只能记到末级科目。")
            if account["frozen"]:
                raise FinanceError("ACCOUNT_FROZEN", f"{label}（{account['name']}）已冻结。")
            node: dict[str, Any] | None = account
            while node is not None:
                if not node["is_active"]:
                    raise FinanceError("ACCOUNT_INACTIVE", f"{label}（{account['name']}）或其上级科目已停用。")
                node = accounts.get(node["parent_code"]) if node["parent_code"] else None
            if account["requires_waybill"] and not line["waybill_no"]:
                raise FinanceError("DIMENSION_REQUIRED", f"{label}（{account['name']}）必须填写运单号。")
            if account["requires_party"] and not line["party_id"]:
                raise FinanceError("DIMENSION_REQUIRED", f"{label}（{account['name']}）必须选择往来单位。")
            if check_aux:
                missing = [text for flag, field, text in AUX_REQUIREMENTS
                           if not line[field] and _required(accounts, account, flag)]
                if missing:
                    raise FinanceError("DIMENSION_REQUIRED", f"{label}（{account['name']}）缺少{'、'.join(missing)}。",
                                       details={"line_no": line["line_no"], "missing": missing})
        project_ids = sorted({int(line["project_id"]) for line in lines if line["project_id"]})
        if project_ids:
            cursor.execute(
                f"SELECT id, name, is_active FROM finance_projects WHERE id IN ({', '.join(['%s'] * len(project_ids))}) FOR SHARE",
                tuple(project_ids),
            )
            projects = {int(row["id"]): row for row in fetchall(cursor)}
            for project_id in project_ids:
                if project_id not in projects:
                    raise FinanceError("PROJECT_NOT_FOUND", f"项目 {project_id} 不存在。")
                if not projects[project_id]["is_active"]:
                    inactive = FinanceError("PROJECT_INACTIVE", f"项目“{projects[project_id]['name']}”已停用。")
        party_ids = sorted({int(line["party_id"]) for line in lines if line["party_id"]})
        if party_ids:
            cursor.execute(
                f"SELECT id, name, is_active FROM finance_parties WHERE id IN ({', '.join(['%s'] * len(party_ids))}) FOR SHARE",
                tuple(party_ids),
            )
            parties = {int(row["id"]): row for row in fetchall(cursor)}
            for party_id in party_ids:
                if party_id not in parties:
                    raise FinanceError("PARTY_NOT_FOUND", f"往来单位 {party_id} 不存在。")
                if not parties[party_id]["is_active"]:
                    inactive = FinanceError("PARTY_INACTIVE", f"往来单位“{parties[party_id]['name']}”已停用。")
        if inactive and not self._exact_profit_clearance(cursor, voucher, lines):
            raise inactive

    def submit_voucher(self, voucher_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        voucher_id = int(voucher_id)
        revision = expected_revision((payload or {}).get("expected_revision"))

        return self._write(request_id=request_id, action="voucher.submit", target_type="voucher", target_id=voucher_id,
                           payload={"expected_revision": revision}, actor=actor,
                           work=lambda cursor: self._submit_in_tx(cursor, voucher_id, actor, revision=revision))

    def _submit_in_tx(self, cursor: Any, voucher_id: int, actor: FinanceActor, *, revision: int | None = None) -> dict[str, Any]:
        """Post a draft inside the caller's transaction (the single GL write path)."""

        self._load_settings(cursor, lock="FOR SHARE")  # settings before the voucher row, as every writer does
        voucher = self._voucher_row(cursor, voucher_id, lock="FOR UPDATE")
        if voucher["status"] != "draft":
            raise FinanceError("VOUCHER_NOT_DRAFT", "凭证已提交或已作废。")
        if revision is not None and int(voucher["revision"]) != revision:
            raise FinanceError("FINANCE_REVISION_CONFLICT", "凭证已被他人修改，请刷新后重试。")
        debit, credit = self._post_gl(cursor, voucher, actor)
        voucher_no = self._next_voucher_no(cursor, voucher["period_month"])
        cursor.execute(
            "UPDATE finance_vouchers SET status='submitted', voucher_no=%s, total_debit=%s, total_credit=%s,"
            " submitted_by=%s, submitted_at=CURRENT_TIMESTAMP(6), revision=revision+1 WHERE id=%s",
            (voucher_no, debit, credit, actor.label, voucher_id),
        )
        return self._full_voucher(cursor, voucher_id)

    def _post_gl(self, cursor: Any, voucher: dict[str, Any], actor: FinanceActor) -> tuple[Decimal, Decimal]:
        """Check the voucher's current lines and write them to the GL; returns (debit, credit).

        Shared by first submission and by re-posting an edited, unreviewed voucher
        (whose earlier GL rows were reversed first by ``_reverse_gl``).
        """

        voucher_id = int(voucher["id"])
        settings = self._load_settings(cursor, lock="FOR SHARE")
        start_month = settings["start_month"]
        if not start_month:
            raise FinanceError("START_MONTH_REQUIRED", "请先在财务设置中设定总账启用月。")
        period = voucher["period_month"]
        if period < start_month:
            raise FinanceError("BEFORE_START_MONTH", f"记账日期早于总账启用月 {start_month}。")
        if voucher["voucher_type"] == "opening" and period != start_month:
            raise FinanceError("OPENING_OUTSIDE_START_MONTH", f"期初凭证只能记在启用月 {start_month}。")
        cursor.execute(
            f"SELECT id, line_no, {_GL_COPY_COLUMNS} FROM finance_voucher_lines WHERE voucher_id=%s ORDER BY line_no FOR SHARE",
            (voucher_id,),
        )
        lines = fetchall(cursor)
        if len(lines) < 2:
            raise FinanceError("VOUCHER_TOO_FEW_LINES", "凭证至少需要两行分录。")
        debit = sum((Decimal(line["debit"]) for line in lines), Decimal("0"))
        credit = sum((Decimal(line["credit"]) for line in lines), Decimal("0"))
        if debit != credit:
            raise FinanceError("VOUCHER_UNBALANCED", f"借贷不平：借方 {debit:.2f}，贷方 {credit:.2f}。",
                               details={"total_debit": format(debit, "f"), "total_credit": format(credit, "f")})
        if debit <= 0:
            raise FinanceError("VOUCHER_ZERO", "凭证金额不能为 0。")
        self._lock_open_period(cursor, period, exclusive=voucher["voucher_type"] == "closing")
        # 必填网点/业务线/项目只管人工录的记账凭证；系统生成的凭证（期初、结转、工资、固定资产、日记账、开单确认）不受影响。
        self._check_postable_accounts(cursor, lines, voucher)
        cursor.executemany(
            "INSERT INTO finance_gl_entries (voucher_id, voucher_line_id, entry_kind, posting_date, period_month,"
            f" {_GL_COPY_COLUMNS}, created_by) VALUES (%s, %s, 'original', %s, %s, {', '.join(['%s'] * (_GL_COPY_COUNT + 1))})",
            [
                (voucher_id, line["id"], voucher["posting_date"], period, line["account_code"], line["debit"],
                 line["credit"], line["summary"], line["site_code"], line["source_id"], line["business_line"],
                 line["fee_level"], line["waybill_no"], line["party_id"], line["project_id"], line["source_line_id"], actor.label)
                for line in lines
            ],
        )
        self._verify_posted(cursor, voucher_id, count=len(lines), debit=debit, credit=credit)
        recorded = self._record_open_items(cursor, voucher_id)
        cursor.execute(
            "SELECT COUNT(*) AS n FROM finance_gl_entries g JOIN finance_accounts a ON a.code=g.account_code"
            " WHERE g.voucher_id=%s AND g.entry_kind='original' AND g.is_cancelled=0 AND a.requires_party=1",
            (voucher_id,),
        )
        if recorded != int(fetchone(cursor)["n"]):
            raise FinanceError("GL_READBACK_MISMATCH", "往来未清项与总账分录数量不一致，本次提交已撤销。", http_status=500)
        return debit, credit

    @staticmethod
    def _verify_posted(cursor: Any, voucher_id: int, *, count: int, debit: Decimal, credit: Decimal) -> None:
        cursor.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(debit), 0) AS d, COALESCE(SUM(credit), 0) AS c"
            " FROM finance_gl_entries WHERE voucher_id=%s AND entry_kind='original' AND is_cancelled=0",
            (voucher_id,),
        )
        row = fetchone(cursor)
        if int(row["n"]) != count or Decimal(row["d"]) != debit or Decimal(row["c"]) != credit or debit != credit:
            raise FinanceError("GL_READBACK_MISMATCH", "总账回读与凭证不一致，本次提交已撤销。", http_status=500)

    def cancel_voucher(self, voucher_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """Reverse a submitted voucher in its own (still open) period."""

        voucher_id = int(voucher_id)
        payload = payload or {}
        revision = expected_revision(payload.get("expected_revision"))
        reason = optional_text(payload.get("reason"), "作废原因", 255)
        if not reason:
            raise FinanceValidationError("请填写作废原因。", code="CANCEL_REASON_REQUIRED")

        return self._write(request_id=request_id, action="voucher.cancel", target_type="voucher", target_id=voucher_id,
                           payload={"expected_revision": revision, "reason": reason}, actor=actor,
                           work=lambda cursor: self._cancel_in_tx(cursor, voucher_id, reason, actor, revision=revision))

    def _cancel_in_tx(
        self, cursor: Any, voucher_id: int, reason: str, actor: FinanceActor, *, revision: int | None = None,
    ) -> dict[str, Any]:
        """Reverse a submitted voucher inside the caller's transaction."""

        voucher = self._voucher_row(cursor, voucher_id, lock="FOR UPDATE")
        if voucher["status"] != "submitted":
            raise FinanceError("VOUCHER_NOT_SUBMITTED", "只有已提交的凭证可以作废。")
        if voucher["ref_type"] == "payroll":
            raise FinanceError("VOUCHER_NOT_EDITABLE", "工资发放凭证不能作废，请在“工资”页删除发放凭证（未审核时）。")
        if voucher["ref_type"] == "fixed_asset":
            # 财务第④期：卡片状态跟着这张凭证，只能在固定资产页撤销。
            raise FinanceError("VOUCHER_NOT_EDITABLE", "固定资产生成的凭证不能作废，请在“固定资产”页撤销变动（未审核时）。")
        if revision is not None and int(voucher["revision"]) != revision:
            raise FinanceError("FINANCE_REVISION_CONFLICT", "凭证已被他人修改，请刷新后重试。")
        if voucher["ref_type"] == "import":
            from shared.finance.driver_finance import guard_driver_reversal
            from shared.finance.order_posting import guard_adjustment_reversal
            from shared.finance.xinxiang_posting import release as release_xinxiang
            release_xinxiang(cursor, voucher_id)
            guard_driver_reversal(cursor, self.book_id, voucher_id)
            guard_adjustment_reversal(cursor, voucher_id)
            cursor.execute(
                "SELECT 1 FROM finance_voucher_sources s JOIN finance_order_charges f ON f.selected_order=s.source_id"
                " JOIN finance_voucher_sources p ON p.kind='platform' AND p.active=1 AND p.source_id=f.id"
                " WHERE s.book_id=%s AND s.voucher_id=%s AND s.kind='cost' AND s.active=1 LIMIT 1",
                (self.book_id, voucher_id))
            if cursor.fetchone():
                raise FinanceError("SETTLEMENT_POSTED", "请先更正已关联的平台结算凭证。")
        self._reverse_gl(cursor, voucher, actor, "作废")
        if voucher["ref_type"] == "import":
            cursor.execute("UPDATE finance_voucher_sources SET active=0 WHERE book_id=%s AND voucher_id=%s", (self.book_id,voucher_id))
        cursor.execute(
            "UPDATE finance_vouchers SET status='cancelled', cancelled_by=%s, cancelled_at=CURRENT_TIMESTAMP(6),"
            " cancel_reason=%s, revision=revision+1 WHERE id=%s",
            (actor.label, reason, voucher_id),
        )
        return self._full_voucher(cursor, voucher_id)

    def _reverse_gl(self, cursor: Any, voucher: dict[str, Any], actor: FinanceActor, label: str) -> None:
        """Mirror every active GL row of a submitted voucher and flag both sides cancelled.

        The voucher's period must be open and its open items unallocated. Used by
        冲销, by deleting an unreviewed voucher and before re-posting an edit.
        """

        voucher_id = int(voucher["id"])
        self._lock_open_period(cursor, voucher["period_month"])
        cursor.execute(
            "SELECT COUNT(*) AS n FROM finance_reconciliation_items i JOIN finance_gl_entries g ON g.id=i.gl_entry_id"
            " WHERE g.voucher_id=%s AND i.is_active=1", (voucher_id,),
        )
        if int(fetchone(cursor)["n"]):
            raise FinanceError("VOUCHER_RECONCILED", "这张凭证的资金分录已与银行对账单核对，请先在“银行对账”里取消核对。")
        self._release_open_items(cursor, voucher_id)
        cursor.execute(
            f"SELECT id, voucher_line_id, posting_date, period_month, {_GL_COPY_COLUMNS} FROM finance_gl_entries"
            " WHERE voucher_id=%s AND entry_kind='original' AND is_cancelled=0 ORDER BY id FOR UPDATE",
            (voucher_id,),
        )
        originals = fetchall(cursor)
        if not originals:
            raise FinanceError("GL_READBACK_MISMATCH", "该凭证没有有效分录，无法处理。", http_status=500)
        cursor.executemany(
            "INSERT INTO finance_gl_entries (voucher_id, voucher_line_id, entry_kind, posting_date, period_month,"
            f" {_GL_COPY_COLUMNS}, is_cancelled, created_by) VALUES (%s, %s, 'reversal', %s, %s, {', '.join(['%s'] * (_GL_COPY_COUNT + 2))})",
            [
                (voucher_id, row["voucher_line_id"], row["posting_date"], row["period_month"], row["account_code"],
                 row["credit"], row["debit"], f"{label}：{row['summary']}"[:255], row["site_code"], row["source_id"],
                 row["business_line"], row["fee_level"], row["waybill_no"], row["party_id"], row["project_id"], row["source_line_id"],
                 1, actor.label)
                for row in originals
            ],
        )
        cursor.execute(
            "UPDATE finance_gl_entries SET is_cancelled=1 WHERE voucher_id=%s AND entry_kind='original'", (voucher_id,)
        )
        cursor.execute(
            "SELECT account_code, SUM(debit) - SUM(credit) AS net, SUM(is_cancelled=0) AS active"
            " FROM finance_gl_entries WHERE voucher_id=%s GROUP BY account_code",
            (voucher_id,),
        )
        if any(Decimal(row["net"]) != 0 or int(row["active"]) for row in fetchall(cursor)):
            raise FinanceError("GL_READBACK_MISMATCH", f"{label}回读不为零，本次操作已撤销。", http_status=500)
