"""期初余额 (opening balances) with 本年累计 for a mid-year start (财务第①期, 2026-12-05).

Following 精斗云/好会计: one row per leaf account (per party for accounts that
require one) holding the start-month opening balance in the account's normal
direction plus 本年累计借方/贷方 (January up to the month before the start
month). 年初余额 is derived: opening − ytd debit + ytd credit for debit-normal
accounts (mirrored for credit-normal). Profit-and-loss accounts carry only
本年累计 (actual amounts), which the year-to-date profit and loss adds.

Saving replaces the whole table and, when the opening balances balance, posts
one opening voucher (``ref_type='opening_balance'``) dated the first day of the
start month; that voucher changes only through this grid. Only while the
start month is open.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from shared.finance.db import fetchall, fetchone
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import FinanceActor, parse_account_code, parse_amount
from shared.finance.xlsx import read_xlsx_rows, write_xlsx

ZERO = Decimal("0")
OPENING_REF = "opening_balance"
MAX_ROWS = 3000
XLSX_HEADER = ["科目代码", "科目名称", "往来单位", "期初余额", "本年累计借方", "本年累计贷方"]
_ROW_FIELDS = {"account_code", "party_id", "balance", "ytd_debit", "ytd_credit"}


def _signed(value: Any, label: str) -> Decimal:
    """An opening balance may be negative (balance on the opposite side)."""

    text = str(value or "").strip().replace(",", "")
    if text.startswith("-"):
        return -parse_amount(text[1:], label)
    return parse_amount(text, label)


def _text(value: Decimal) -> str:
    return f"{value:.4f}"


def _debit_net(row: dict[str, Any], normal: str) -> Decimal:
    return row["balance"] if normal == "debit" else -row["balance"]


def trial(rows: list[dict[str, Any]], accounts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """试算平衡 of the opening balances and of 本年累计."""

    debit = credit = ytd_debit = ytd_credit = ZERO
    for row in rows:
        net = _debit_net(row, accounts[row["account_code"]]["normal_balance"])
        if net > 0:
            debit += net
        else:
            credit -= net
        ytd_debit += row["ytd_debit"]
        ytd_credit += row["ytd_credit"]
    return {"opening_debit": _text(debit), "opening_credit": _text(credit), "opening_balanced": debit == credit,
            "ytd_debit": _text(ytd_debit), "ytd_credit": _text(ytd_credit), "ytd_balanced": ytd_debit == ytd_credit,
            "balanced": debit == credit and ytd_debit == ytd_credit}


class OpeningBalancesMixin:
    @staticmethod
    def _opening_accounts(cursor: Any) -> dict[str, dict[str, Any]]:
        cursor.execute(
            "SELECT code, name, parent_code, root_type, normal_balance, is_group, is_active, frozen, requires_party,"
            " requires_waybill FROM finance_accounts ORDER BY code"
        )
        return {row["code"]: row for row in fetchall(cursor)}

    @staticmethod
    def _opening_rows(cursor: Any, *, lock: str = "") -> list[dict[str, Any]]:
        cursor.execute(
            "SELECT o.account_code, o.party_id, p.name AS party_name, o.balance, o.ytd_debit, o.ytd_credit"
            f" FROM finance_opening_balances o LEFT JOIN finance_parties p ON p.id=o.party_id ORDER BY o.account_code, p.name {lock}"
        )
        return [{**row, "balance": Decimal(row["balance"]), "ytd_debit": Decimal(row["ytd_debit"]),
                 "ytd_credit": Decimal(row["ytd_credit"])} for row in fetchall(cursor)]

    @staticmethod
    def _opening_voucher(cursor: Any, *, lock: str = "") -> dict[str, Any] | None:
        cursor.execute(
            "SELECT id, voucher_no, status, period_month, voucher_type, ref_type, revision, reviewed_at, reviewed_by"
            f" FROM finance_vouchers WHERE ref_type=%s AND status='submitted' ORDER BY id DESC LIMIT 1 {lock}",
            (OPENING_REF,),
        )
        return fetchone(cursor)

    def _opening_ytd(self, cursor: Any, year: int) -> dict[str, tuple[Decimal, Decimal]]:
        """本年累计 per account for the start year (empty for other years or a January start)."""

        start_month = self._load_settings(cursor)["start_month"]
        if not start_month or int(start_month[:4]) != year or start_month.endswith("-01"):
            return {}
        cursor.execute("SELECT account_code, SUM(ytd_debit) AS d, SUM(ytd_credit) AS c FROM finance_opening_balances"
                       " GROUP BY account_code")
        return {row["account_code"]: (Decimal(row["d"]), Decimal(row["c"])) for row in fetchall(cursor)}

    def _opening_check(self, cursor: Any) -> tuple[bool, str]:
        """Close check for the start month: the opening grid (if any) balances and is posted."""

        cursor.execute("SELECT COUNT(*) AS n FROM finance_opening_balances")
        if not int(fetchone(cursor)["n"]):
            return True, "未录期初"
        result = trial(self._opening_rows(cursor), self._opening_accounts(cursor))
        if not result["opening_balanced"]:
            return False, f"期初借 {Decimal(result['opening_debit']):.2f}、贷 {Decimal(result['opening_credit']):.2f}"
        if not result["ytd_balanced"]:
            return False, f"本年累计借 {Decimal(result['ytd_debit']):.2f}、贷 {Decimal(result['ytd_credit']):.2f}"
        return True, ""

    def get_opening_balances(self) -> dict[str, Any]:
        def work(cursor: Any) -> dict[str, Any]:
            start_month = self._load_settings(cursor)["start_month"]
            accounts = self._opening_accounts(cursor)
            rows = self._opening_rows(cursor)
            editable = False
            if start_month:
                cursor.execute("SELECT status FROM finance_periods WHERE period_month=%s", (start_month,))
                period = fetchone(cursor)
                editable = not period or period["status"] == "open"
            voucher = self._opening_voucher(cursor)
            return {
                "start_month": start_month,
                "has_ytd": bool(start_month) and not start_month.endswith("-01"),
                "editable": editable,
                "rows": [{"account_code": r["account_code"], "party_id": r["party_id"], "party_name": r["party_name"],
                          "balance": _text(r["balance"]), "ytd_debit": _text(r["ytd_debit"]), "ytd_credit": _text(r["ytd_credit"])}
                         for r in rows],
                "trial": trial(rows, accounts),
                "voucher": None if voucher is None else {
                    "id": int(voucher["id"]), "voucher_no": voucher["voucher_no"],
                    "reviewed": bool(voucher["reviewed_at"]), "reviewed_by": voucher["reviewed_by"]},
            }

        return self._read(work)

    @staticmethod
    def _parse_opening_rows(payload: Any, accounts: dict[str, dict[str, Any]], has_ytd: bool) -> list[dict[str, Any]]:
        if not isinstance(payload, dict) or set(payload) - {"rows"}:
            raise FinanceValidationError("期初余额内容无效。")
        raw_rows = payload.get("rows")
        if not isinstance(raw_rows, list) or len(raw_rows) > MAX_ROWS:
            raise FinanceValidationError(f"期初余额最多 {MAX_ROWS} 行。")
        rows, seen = [], set()
        for index, raw in enumerate(raw_rows, start=1):
            if not isinstance(raw, dict) or set(raw) - _ROW_FIELDS:
                raise FinanceValidationError(f"第 {index} 行内容无效。")
            code = parse_account_code(raw.get("account_code"))
            account = accounts.get(code)
            label = f"科目 {code}"
            if account is None:
                raise FinanceValidationError(f"{label} 不存在。", code="ACCOUNT_NOT_FOUND")
            label = f"科目 {code} {account['name']}"
            party_id = raw.get("party_id")
            if party_id in (None, ""):
                party_id = None
            elif isinstance(party_id, bool) or not isinstance(party_id, int) or party_id <= 0:
                raise FinanceValidationError(f"{label} 的往来单位无效。")
            row = {"account_code": code, "party_id": party_id, "balance": _signed(raw.get("balance"), f"{label}期初余额"),
                   "ytd_debit": parse_amount(raw.get("ytd_debit"), f"{label}本年累计借方"),
                   "ytd_credit": parse_amount(raw.get("ytd_credit"), f"{label}本年累计贷方")}
            if not any((row["balance"], row["ytd_debit"], row["ytd_credit"])):
                continue
            if account["is_group"]:
                raise FinanceValidationError(f"{label} 有下级科目，请录到末级科目。", code="ACCOUNT_NOT_LEAF")
            if account["requires_party"] and party_id is None:
                raise FinanceValidationError(f"{label} 需要按往来单位分别录入。", code="DIMENSION_REQUIRED")
            if not account["requires_party"] and party_id is not None:
                raise FinanceValidationError(f"{label} 不按往来单位核算，不要选择往来单位。")
            if account["root_type"] == "profit_loss" and row["balance"]:
                raise FinanceValidationError(f"{label} 是损益类科目，期初余额应为 0，只填本年累计发生额。")
            if account["requires_waybill"] and row["balance"]:
                raise FinanceValidationError(f"{label} 要求运单号，不能录期初余额；请先在科目设置里取消“必填运单号”。")
            if not has_ytd and (row["ytd_debit"] or row["ytd_credit"]):
                raise FinanceValidationError("启用月是 1 月，不需要填本年累计。")
            key = (code, party_id)
            if key in seen:
                raise FinanceValidationError(f"{label} 重复录入。")
            seen.add(key)
            rows.append(row)
        return rows

    def save_opening_balances(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        def work(cursor: Any) -> dict[str, Any]:
            settings = self._load_settings(cursor, lock="FOR UPDATE")
            start_month = settings["start_month"]
            if not start_month:
                raise FinanceError("START_MONTH_REQUIRED", "请先在财务设置中设定总账启用月。")
            self._lock_open_period(cursor, start_month)
            accounts = self._opening_accounts(cursor)
            rows = self._parse_opening_rows(payload, accounts, not start_month.endswith("-01"))
            party_ids = sorted({r["party_id"] for r in rows if r["party_id"]})
            if party_ids:
                cursor.execute(f"SELECT id FROM finance_parties WHERE id IN ({', '.join(['%s'] * len(party_ids))})", tuple(party_ids))
                if len(fetchall(cursor)) != len(party_ids):
                    raise FinanceValidationError("所选往来单位不存在。", code="PARTY_NOT_FOUND")
            self._opening_rows(cursor, lock="FOR UPDATE")
            cursor.execute("DELETE FROM finance_opening_balances")
            if rows:
                cursor.executemany(
                    "INSERT INTO finance_opening_balances (account_code, party_id, balance, ytd_debit, ytd_credit, updated_by)"
                    " VALUES (%s, %s, %s, %s, %s, %s)",
                    [(r["account_code"], r["party_id"], format(r["balance"], "f"), format(r["ytd_debit"], "f"),
                      format(r["ytd_credit"], "f"), actor.label) for r in rows],
                )
            result = trial(rows, accounts)
            voucher_id = self._post_opening_voucher(cursor, rows, accounts, start_month, actor, request_id,
                                                    post=result["opening_balanced"])
            stored = self._opening_rows(cursor)
            if len(stored) != len(rows) or trial(stored, accounts) != result:
                raise FinanceError("OPENING_READBACK_MISMATCH", "期初余额回读不一致，本次保存已撤销。", http_status=500)
            return {"id": voucher_id, "count": len(rows), "trial": result, "voucher_id": voucher_id}

        return self._write(request_id=request_id, action="opening.save", target_type="opening", target_id="all",
                           payload=payload, actor=actor, work=work)

    def _post_opening_voucher(
        self, cursor: Any, rows: list[dict[str, Any]], accounts: dict[str, dict[str, Any]], start_month: str,
        actor: FinanceActor, request_id: Any, *, post: bool,
    ) -> int | None:
        """Replace the opening voucher's GL rows; an existing one keeps its number and becomes 未审核 again."""

        base = {"site_code": None, "source_id": None, "business_line": None, "fee_level": None, "waybill_no": None,
                "summary": "期初余额"}
        lines = []
        for row in rows:
            net = _debit_net(row, accounts[row["account_code"]]["normal_balance"])
            if net:
                lines.append({**base, "line_no": len(lines) + 1, "account_code": row["account_code"], "party_id": row["party_id"],
                              "debit": net if net > 0 else ZERO, "credit": -net if net < 0 else ZERO})
        existing = self._opening_voucher(cursor, lock="FOR UPDATE")
        if existing:
            self._reverse_gl(cursor, existing, actor, "期初修改前")
        if not (post and lines):
            if existing:
                cursor.execute(
                    "UPDATE finance_vouchers SET status='deleted', voucher_no=NULL, deleted_by=%s, deleted_at=CURRENT_TIMESTAMP(6),"
                    " revision=revision+1 WHERE id=%s", (actor.label, existing["id"]),
                )
            return None
        year, month = int(start_month[:4]), int(start_month[5:])
        voucher = {"voucher_type": "opening", "posting_date": dt.date(year, month, 1), "period_month": start_month,
                   "summary": "期初余额", "attachment_count": 0, "lines": lines}
        total_debit, total_credit = self._totals(voucher)
        if existing is None:
            voucher_id = self._insert_draft(cursor, voucher, str(uuid.uuid5(uuid.UUID(str(request_id)), "opening")), actor,
                                            ref_type=OPENING_REF, ref_id=start_month)
            self._submit_in_tx(cursor, voucher_id, actor)
            return voucher_id
        voucher_id = int(existing["id"])
        cursor.execute("DELETE FROM finance_voucher_lines WHERE voucher_id=%s", (voucher_id,))
        cursor.execute(
            "UPDATE finance_vouchers SET posting_date=%s, period_month=%s, total_debit=%s, total_credit=%s,"
            " reviewed_by=NULL, reviewed_by_id=NULL, reviewed_at=NULL, revision=revision+1 WHERE id=%s",
            (voucher["posting_date"], start_month, total_debit, total_credit, voucher_id),
        )
        self._insert_lines(cursor, voucher_id, voucher)
        self._post_gl(cursor, self._voucher_row(cursor, voucher_id, lock="FOR UPDATE"), actor)
        return voucher_id

    # ---------- Excel ----------
    def opening_balances_xlsx(self, *, blank: bool = False) -> tuple[str, bytes]:
        """The grid as a workbook; with ``blank`` the import template (every leaf account, amounts empty)."""

        def work(cursor: Any) -> tuple[str, bytes]:
            accounts = self._opening_accounts(cursor)
            rows_by_account: dict[str, list[dict[str, Any]]] = {}
            for row in [] if blank else self._opening_rows(cursor):
                rows_by_account.setdefault(row["account_code"], []).append(row)
            sheet: list[list[Any]] = [XLSX_HEADER]
            for code, account in accounts.items():
                if account["is_group"] or not account["is_active"]:
                    continue
                entered = rows_by_account.get(code) or []
                if not entered:
                    sheet.append([code, account["name"], "", "", "", ""])
                for row in entered:
                    sheet.append([code, account["name"], row["party_name"] or "", row["balance"] or "", row["ytd_debit"] or "",
                                  row["ytd_credit"] or ""])
            return ("期初余额模板" if blank else "期初余额"), write_xlsx("期初余额", sheet, widths=(12, 24, 20, 16, 16, 16))

        return self._read(work)

    def parse_opening_balances_xlsx(self, data: bytes) -> dict[str, Any]:
        """Read an uploaded template into grid rows (not saved; the page shows them for checking first)."""

        try:
            sheet = read_xlsx_rows(data)
        except (ValueError, KeyError, IndexError) as exc:
            raise FinanceValidationError(f"无法读取文件：{exc}。") from None
        except Exception:
            raise FinanceValidationError("无法读取文件，请用“下载模板”得到的表格填写后再导入。") from None
        if not sheet or [c.strip() for c in sheet[0][:6]] != XLSX_HEADER:
            raise FinanceValidationError("表头应为：" + "、".join(XLSX_HEADER) + "。请用“下载模板”得到的表格。")

        def amount(text: str, label: str) -> str:
            text = text.replace(",", "").strip()
            if not text:
                return ""
            try:
                value = Decimal(text)
            except InvalidOperation:
                raise FinanceValidationError(f"{label}不是数字：{text}。") from None
            if not value.is_finite():
                raise FinanceValidationError(f"{label}不是数字：{text}。")
            # Excel stores numbers as binary floats (e.g. 1234.5600000000001): round to cents.
            return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")

        def work(cursor: Any) -> dict[str, Any]:
            accounts = self._opening_accounts(cursor)
            cursor.execute("SELECT id, name, party_type FROM finance_parties WHERE is_active=1")
            parties: dict[str, list[int]] = {}
            for party in fetchall(cursor):
                parties.setdefault(party["name"], []).append(int(party["id"]))
            rows, errors = [], []
            for number, cells in enumerate(sheet[1:], start=2):
                cells = (cells + [""] * 6)[:6]
                code, _name, party_name, balance, ytd_debit, ytd_credit = (c.strip() for c in cells)
                if not any((code, balance, ytd_debit, ytd_credit)):
                    continue
                try:
                    values = [amount(balance, f"第 {number} 行期初余额"), amount(ytd_debit, f"第 {number} 行本年累计借方"),
                              amount(ytd_credit, f"第 {number} 行本年累计贷方")]
                except FinanceValidationError as exc:
                    errors.append(exc.message)
                    continue
                if not any(values):
                    continue
                if code not in accounts:
                    errors.append(f"第 {number} 行科目代码 {code or '（空）'} 不存在。")
                    continue
                party_id = None
                if party_name:
                    matches = parties.get(party_name) or []
                    if len(matches) != 1:
                        errors.append(f"第 {number} 行往来单位“{party_name}”" + ("不存在。" if not matches else "有重名，请在页面上选择。"))
                        continue
                    party_id = matches[0]
                rows.append({"account_code": code, "party_id": party_id, "party_name": party_name or None,
                             "balance": values[0] or "0", "ytd_debit": values[1] or "0", "ytd_credit": values[2] or "0"})
            return {"rows": rows, "errors": errors}

        return self._read(work)
