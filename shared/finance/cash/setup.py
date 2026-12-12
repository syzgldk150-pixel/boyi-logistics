"""资金账户、收支类型与核对设置（财务第③期，2026-12-05 用户对照好会计“资金管理”定）.

- 资金账户：每个资金科目一行（现金 1001、银行 1002 下按开户行分的明细、微信、支付宝、融辉预付款），
  记开户行、账号、银行对账单期初、Excel 列对应和融辉取数账号。银行账户由超级管理员新增，
  系统在 1002 下分配下一个明细科目（100201 起）；每个资金账户自带一个“页面导入”来源。
- 收支类型：名称、方向、对方科目、关键字；内部转账类型不带对方科目，录入时选另一资金账户。
- 核对设置：自动核对时允许的日期相差天数、是否要求户名相同。
资金账户、收支类型、核对设置只有超级管理员可以改。
"""

from __future__ import annotations

import datetime as dt
import json
import re
from decimal import Decimal
from typing import Any

from shared.finance.gl.period_sql import CARRY
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.models import FinanceActor, expected_revision, optional_text, parse_account_code, parse_amount, parse_date
from shared.finance.platform_bills import PLATFORM_BILL_ACCOUNTS, bill_account_ids

FUND_KINDS = {"cash": "现金", "bank": "银行", "wechat": "微信", "alipay": "支付宝", "platform": "平台预付款"}
FUND_PARENTS = ("1001", "1002", "1012")
BANK_PARENT = "1002"
MAX_KEYWORDS = 500
FUND_COLUMNS = (
    "f.id, f.account_code, f.kind, f.display_name, f.bank_name, f.account_no, f.import_source_id, f.statement_opening_date,"
    " f.statement_opening_balance, f.import_mapping_json, f.platform_account_id, f.sort_order, f.is_enabled, f.revision, f.daily_scope, f.daily_owner,"
    " f.updated_by, f.updated_at, a.name AS account_name, a.is_group, a.is_active AS account_active"
)
_CATEGORY_COLUMNS = "id, name, direction, counter_account, is_transfer, keywords, sort_order, is_active, revision, updated_by"


def _require_super_admin(actor: FinanceActor, what: str) -> None:
    if not actor.is_super_admin:
        raise FinanceError("SUPER_ADMIN_REQUIRED", f"{what}只有超级管理员可以修改。", http_status=403)


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def fund_view(row: dict[str, Any]) -> dict[str, Any]:
    balance = row.get("statement_opening_balance")
    return {"id": int(row["id"]), "account_code": row["account_code"], "kind": row["kind"], "kind_text": FUND_KINDS[row["kind"]],
            "display_name": row["display_name"], "bank_name": row["bank_name"], "account_no": row["account_no"],
            "account_name": row["account_name"], "import_source_id": int(row["import_source_id"]),
            "statement_opening_date": row["statement_opening_date"].isoformat() if row["statement_opening_date"] else None,
            "statement_opening_balance": None if balance is None else f"{Decimal(balance):.4f}",
            "daily_scope": row["daily_scope"], "daily_owner": row["daily_owner"],
            "import_mapping": _json(row["import_mapping_json"]), "platform_account_id": row["platform_account_id"],
            "sort_order": int(row["sort_order"]), "is_enabled": bool(row["is_enabled"]), "revision": int(row["revision"]),
            "updated_by": row["updated_by"]}


def category_view(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": int(row["id"]), "name": row["name"], "direction": row["direction"], "counter_account": row["counter_account"],
            "counter_name": row.get("counter_name"), "requires_party": bool(row.get("requires_party")),
            "is_transfer": bool(row["is_transfer"]), "keywords": row["keywords"],
            "sort_order": int(row["sort_order"]), "is_active": bool(row["is_active"]), "revision": int(row["revision"]),
            "updated_by": row["updated_by"]}


def split_keywords(text: str) -> list[str]:
    return [word for word in (part.strip() for part in re.split(r"[,，、;；\s]+", text or "")) if word]


def suggest_category(categories: list[dict[str, Any]], direction: str, text: str) -> dict[str, Any] | None:
    """The active category of this direction whose longest keyword occurs in ``text`` (ties: sort order)."""

    best: tuple[int, int, int] | None = None
    chosen = None
    for category in categories:
        if not category["is_active"] or category["direction"] != direction:
            continue
        hits = [len(word) for word in split_keywords(category["keywords"]) if word in text]
        if not hits:
            continue
        rank = (max(hits), -int(category["sort_order"]), -int(category["id"]))
        if best is None or rank > best:
            best, chosen = rank, category
    return chosen


def parse_cash_settings(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != {"date_window_days", "require_counterparty"}:
        raise FinanceValidationError("核对设置无效。")
    days = payload["date_window_days"]
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= 31:
        raise FinanceValidationError("日期相差天数应为 0–31 的整数。")
    if type(payload["require_counterparty"]) is not bool:
        raise FinanceValidationError("是否要求户名相同必须是开关。")
    return {"date_window_days": days, "require_counterparty": payload["require_counterparty"]}


class CashSetupMixin:
    # ---------- 资金账户 ----------
    @staticmethod
    def _fund_rows(cursor: Any, *, enabled_only: bool = False, lock: str = "") -> list[dict[str, Any]]:
        condition = " WHERE f.is_enabled=1" if enabled_only else ""
        cursor.execute(f"SELECT {FUND_COLUMNS} FROM finance_fund_accounts f JOIN finance_accounts a ON a.code=f.account_code"
                       f"{condition} ORDER BY f.sort_order, f.account_code {lock}")
        return fetchall(cursor)

    def _fund_by_code(self, cursor: Any, account_code: Any, *, lock: str = "") -> dict[str, Any]:
        code = parse_account_code(account_code)
        cursor.execute(f"SELECT {FUND_COLUMNS} FROM finance_fund_accounts f JOIN finance_accounts a ON a.code=f.account_code"
                       f" WHERE f.account_code=%s {lock}", (code,))
        row = fetchone(cursor)
        if row is None:
            raise FinanceNotFoundError("资金账户不存在。", code="FUND_ACCOUNT_NOT_FOUND")
        return row

    def list_fund_accounts(self) -> dict[str, Any]:
        def work(cursor: Any) -> dict[str, Any]:
            funds = [fund_view(row) for row in self._fund_rows(cursor)]
            cursor.execute("SELECT is_group FROM finance_accounts WHERE code=%s", (BANK_PARENT,))
            bank = fetchone(cursor)
            cursor.execute("SELECT id, display_name, kind, provider, fund_account, is_enabled FROM finance_sources"
                           " WHERE kind<>'import' AND fund_account IS NOT NULL ORDER BY id")
            connectors: dict[str, list[dict[str, Any]]] = {}
            for row in fetchall(cursor):
                connectors.setdefault(row["fund_account"], []).append(
                    {"id": int(row["id"]), "display_name": row["display_name"], "kind": row["kind"], "provider": row["provider"],
                     "is_enabled": bool(row["is_enabled"])})
            for fund in funds:
                fund["connector_sources"] = connectors.get(fund["account_code"], [])
            return {"accounts": funds, "can_add_bank": bool(bank and bank["is_group"]),
                    "platform_accounts": [{"account_id": key, "label": label} for key, label in PLATFORM_BILL_ACCOUNTS["ronghui"]]}

        return self._read(work)

    def create_fund_account(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """Add a bank account under 1002 (next 1002NN), or register an existing fund leaf as a fund account."""

        _require_super_admin(actor, "资金账户")
        allowed = {"kind", "display_name", "bank_name", "account_no", "account_code", "sort_order"}
        if not isinstance(payload, dict) or set(payload) - allowed:
            raise FinanceValidationError("资金账户内容无效。")
        kind = payload.get("kind")
        if kind not in FUND_KINDS:
            raise FinanceValidationError("请选择资金账户类型。")
        name = optional_text(payload.get("display_name"), "账户名称", 64)
        if not name:
            raise FinanceValidationError("请填写账户名称。", code="FUND_NAME_REQUIRED")
        bank_name = optional_text(payload.get("bank_name"), "开户行", 64) or ""
        account_no = optional_text(payload.get("account_no"), "账号", 64) or ""
        sort_order = payload.get("sort_order", 100)
        if isinstance(sort_order, bool) or not isinstance(sort_order, int) or not -9999 <= sort_order <= 9999:
            raise FinanceValidationError("排序应为整数。")

        def work(cursor: Any) -> dict[str, Any]:
            if kind == "bank" and not payload.get("account_code"):
                cursor.execute("SELECT * FROM finance_accounts WHERE code=%s FOR UPDATE", (BANK_PARENT,))
                parent = fetchone(cursor)
                if parent is None or not parent["is_group"]:
                    raise FinanceError("BANK_PARENT_NOT_GROUP", "银行存款 1002 已经记过账，不能再按开户行分明细；请联系管理员处理。")
                cursor.execute("SELECT code FROM finance_accounts WHERE parent_code=%s", (BANK_PARENT,))
                used = {int(row["code"][4:]) for row in fetchall(cursor) if len(row["code"]) == 6}
                number = next((n for n in range(1, 100) if n not in used), None)
                if number is None:
                    raise FinanceError("BANK_ACCOUNTS_FULL", "银行明细科目已满 99 个。")
                code = f"{BANK_PARENT}{number:02d}"
                cursor.execute(
                    "INSERT INTO finance_accounts (code, name, parent_code, root_type, account_type, normal_balance, is_group,"
                    " cash_flow_category) VALUES (%s, %s, %s, %s, %s, %s, 0, %s)",
                    (code, name, BANK_PARENT, parent["root_type"], parent["account_type"], parent["normal_balance"],
                     parent["cash_flow_category"]),
                )
            else:
                code = parse_account_code(payload.get("account_code"))
                cursor.execute("SELECT code, is_group, account_type FROM finance_accounts WHERE code=%s FOR SHARE", (code,))
                account = fetchone(cursor)
                if (account is None or account["is_group"] or code[:4] not in FUND_PARENTS
                        or account["account_type"] not in ("cash", "bank", "fund")):
                    raise FinanceValidationError("请选择现金、银行存款或其他货币资金下的末级科目（资金在途除外）。",
                                                 code="FUND_ACCOUNT_INVALID")
            cursor.execute("SELECT id FROM finance_fund_accounts WHERE account_code=%s", (code,))
            if fetchone(cursor):
                raise FinanceError("FUND_ACCOUNT_EXISTS", "这个科目已经是资金账户。")
            cursor.execute(
                "INSERT INTO finance_sources (source_key, display_name, kind, provider, fund_account, created_by)"
                " VALUES (%s, %s, 'import', 'import', %s, %s)", (f"import_{code}", f"{name} 对账单导入"[:128], code, actor.label),
            )
            source_id = int(cursor.lastrowid)
            cursor.execute(
                "INSERT INTO finance_fund_accounts (account_code, kind, display_name, bank_name, account_no, import_source_id,"
                " sort_order, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (code, kind, name, bank_name, account_no, source_id, sort_order, actor.label),
            )
            return fund_view(self._fund_by_code(cursor, code))

        return self._write(request_id=request_id, action="fund_account.create", target_type="fund_account", target_id="new",
                           payload=payload, actor=actor, work=work)

    def update_fund_account(self, fund_id: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        _require_super_admin(actor, "资金账户")
        fund_id = int(fund_id)
        allowed = {"display_name", "bank_name", "account_no", "statement_opening_date", "statement_opening_balance",
                   "statement_opening_negative", "platform_account_id", "sort_order", "is_enabled", "expected_revision", "daily_scope", "daily_owner"}
        if not isinstance(payload, dict) or set(payload) - allowed:
            raise FinanceValidationError("资金账户内容无效。")
        revision = expected_revision(payload.get("expected_revision"))
        name = optional_text(payload.get("display_name"), "账户名称", 64)
        if not name:
            raise FinanceValidationError("请填写账户名称。", code="FUND_NAME_REQUIRED")
        opening_date = payload.get("statement_opening_date")
        opening_date = parse_date(opening_date, "对账单期初日期") if opening_date else None
        raw_balance = payload.get("statement_opening_balance")
        opening_balance = None
        if raw_balance not in (None, ""):
            opening_balance = parse_amount(raw_balance, "对账单期初余额")
            if payload.get("statement_opening_negative") is True:
                opening_balance = -opening_balance
        if (opening_date is None) != (opening_balance is None):
            raise FinanceValidationError("对账单期初日期和余额要一起填。", code="STATEMENT_OPENING_INCOMPLETE")
        platform = optional_text(payload.get("platform_account_id"), "融辉账号", 64)
        if platform and platform not in bill_account_ids("ronghui"):
            raise FinanceValidationError("融辉账号无效。")
        sort_order = payload.get("sort_order", 100)
        enabled = payload.get("is_enabled", True)
        if isinstance(sort_order, bool) or not isinstance(sort_order, int) or type(enabled) is not bool:
            raise FinanceValidationError("排序或启用开关无效。")

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT f.*, a.name AS account_name FROM finance_fund_accounts f JOIN finance_accounts a"
                           " ON a.code=f.account_code WHERE f.id=%s FOR UPDATE", (fund_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("资金账户不存在。", code="FUND_ACCOUNT_NOT_FOUND")
            if int(row["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "资金账户已被他人修改，请刷新后重试。")
            scope = payload.get("daily_scope", row["daily_scope"])
            owner = optional_text(payload.get("daily_owner", row["daily_owner"]), "对账负责人", 64)
            if scope not in ("business", "excluded", "unconfirmed"):
                raise FinanceValidationError("每日对账范围无效。")
            if platform and row["kind"] != "platform":
                raise FinanceValidationError("只有平台预付款账户可以绑定融辉账号。")
            cursor.execute(
                "UPDATE finance_fund_accounts SET display_name=%s, bank_name=%s, account_no=%s, statement_opening_date=%s,"
                " statement_opening_balance=%s, platform_account_id=%s, sort_order=%s, is_enabled=%s, daily_scope=%s, daily_owner=%s, updated_by=%s,"
                " revision=revision+1 WHERE id=%s",
                (name, optional_text(payload.get("bank_name"), "开户行", 64) or "",
                 optional_text(payload.get("account_no"), "账号", 64) or "", opening_date,
                 None if opening_balance is None else format(opening_balance, "f"), platform, sort_order, int(enabled), scope, owner,
                 actor.label, fund_id),
            )
            if row["kind"] == "bank" and row["account_name"] != name:
                cursor.execute("UPDATE finance_accounts SET name=%s, revision=revision+1 WHERE code=%s", (name, row["account_code"]))
            return fund_view(self._fund_by_code(cursor, row["account_code"]))

        return self._write(request_id=request_id, action="fund_account.update", target_type="fund_account", target_id=fund_id,
                           payload=payload, actor=actor, work=work)

    # ---------- 收支类型 ----------
    @staticmethod
    def _category_rows(cursor: Any) -> list[dict[str, Any]]:
        cursor.execute(f"SELECT c.{_CATEGORY_COLUMNS.replace(', ', ', c.')}, a.name AS counter_name,"
                       " COALESCE(a.requires_party, 0) AS requires_party FROM finance_cash_categories c"
                       " LEFT JOIN finance_accounts a ON a.code=c.counter_account ORDER BY c.direction, c.sort_order, c.id")
        return fetchall(cursor)

    def list_cash_categories(self) -> list[dict[str, Any]]:
        return self._read(lambda cursor: [category_view(row) for row in self._category_rows(cursor)])

    def save_cash_category(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        _require_super_admin(actor, "收支类型")
        allowed = {"id", "name", "direction", "counter_account", "is_transfer", "keywords", "sort_order", "is_active",
                   "expected_revision"}
        if not isinstance(payload, dict) or set(payload) - allowed:
            raise FinanceValidationError("收支类型内容无效。")
        category_id = payload.get("id")
        if category_id is not None and (isinstance(category_id, bool) or not isinstance(category_id, int) or category_id < 1):
            raise FinanceValidationError("收支类型编号无效。")
        name = optional_text(payload.get("name"), "名称", 32)
        if not name:
            raise FinanceValidationError("请填写收支类型名称。", code="CATEGORY_NAME_REQUIRED")
        direction = payload.get("direction")
        if direction not in ("in", "out"):
            raise FinanceValidationError("请选择收入或支出。")
        is_transfer = payload.get("is_transfer", False)
        is_active = payload.get("is_active", True)
        sort_order = payload.get("sort_order", 0)
        if type(is_transfer) is not bool or type(is_active) is not bool or isinstance(sort_order, bool) or not isinstance(sort_order, int):
            raise FinanceValidationError("开关或排序无效。")
        keywords = "，".join(split_keywords(optional_text(payload.get("keywords"), "关键字", MAX_KEYWORDS) or ""))[:MAX_KEYWORDS]
        counter = None if is_transfer else parse_account_code(payload.get("counter_account"))
        revision = expected_revision(payload.get("expected_revision")) if category_id else None

        def work(cursor: Any) -> dict[str, Any]:
            if counter:
                cursor.execute("SELECT is_group, is_active, frozen FROM finance_accounts WHERE code=%s FOR SHARE", (counter,))
                account = fetchone(cursor)
                if not account or account["is_group"] or not account["is_active"] or account["frozen"]:
                    raise FinanceValidationError("对方科目必须是已启用、未冻结的末级科目。", code="CATEGORY_ACCOUNT_INVALID")
                if counter[:4] in FUND_PARENTS:
                    raise FinanceValidationError("对方是资金账户的请用“内部转账”类型。", code="CATEGORY_ACCOUNT_INVALID")
            cursor.execute("SELECT id FROM finance_cash_categories WHERE name=%s AND id<>%s", (name, category_id or 0))
            if fetchone(cursor):
                raise FinanceError("CATEGORY_NAME_TAKEN", f"已有名为“{name}”的收支类型。")
            values = (name, direction, counter, int(is_transfer), keywords, sort_order, int(is_active), actor.label)
            if category_id:
                cursor.execute("SELECT revision FROM finance_cash_categories WHERE id=%s FOR UPDATE", (category_id,))
                row = fetchone(cursor)
                if row is None:
                    raise FinanceNotFoundError("收支类型不存在。", code="CATEGORY_NOT_FOUND")
                if int(row["revision"]) != revision:
                    raise FinanceError("FINANCE_REVISION_CONFLICT", "收支类型已被他人修改，请刷新后重试。")
                cursor.execute("UPDATE finance_cash_categories SET name=%s, direction=%s, counter_account=%s, is_transfer=%s,"
                               " keywords=%s, sort_order=%s, is_active=%s, updated_by=%s, revision=revision+1 WHERE id=%s",
                               (*values, category_id))
                saved = category_id
            else:
                cursor.execute("INSERT INTO finance_cash_categories (name, direction, counter_account, is_transfer, keywords,"
                               " sort_order, is_active, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", values)
                saved = int(cursor.lastrowid)
            return next(category_view(row) for row in self._category_rows(cursor) if int(row["id"]) == saved)

        return self._write(request_id=request_id, action="cash_category.save", target_type="cash_category",
                           target_id=category_id or "new", payload=payload, actor=actor, work=work)

    # ---------- 核对设置 ----------
    @staticmethod
    def _cash_settings(cursor: Any, *, lock: str = "") -> dict[str, Any]:
        cursor.execute(f"SELECT content_json, revision, updated_by FROM finance_cash_settings WHERE id=1 {lock}")
        row = fetchone(cursor)
        if row is None:
            raise FinanceError("FINANCE_SETTINGS_MISSING", "核对设置缺失，请确认迁移 105 已执行。", http_status=503)
        return {"settings": parse_cash_settings(_json(row["content_json"])), "revision": int(row["revision"]),
                "updated_by": row["updated_by"]}

    def get_cash_settings(self) -> dict[str, Any]:
        return self._read(lambda cursor: self._cash_settings(cursor))

    def save_cash_settings(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        _require_super_admin(actor, "核对设置")
        if not isinstance(payload, dict) or set(payload) - {"settings", "expected_revision"}:
            raise FinanceValidationError("核对设置无效。")
        revision = expected_revision(payload.get("expected_revision"))
        settings = parse_cash_settings(payload.get("settings"))

        def work(cursor: Any) -> dict[str, Any]:
            if self._cash_settings(cursor, lock="FOR UPDATE")["revision"] != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "核对设置已被他人修改，请刷新后重试。")
            cursor.execute("UPDATE finance_cash_settings SET content_json=%s, updated_by=%s, revision=revision+1 WHERE id=1",
                           (json_text(settings), actor.label))
            return self._cash_settings(cursor)

        return self._write(request_id=request_id, action="cash_settings.save", target_type="cash_settings", target_id=1,
                           payload={"settings": settings, "expected_revision": revision}, actor=actor, work=work)

    # ---------- shared reads ----------
    @staticmethod
    def _gl_balance_before(cursor: Any, account_code: str, day: dt.date, *, opening: bool = False) -> Decimal:
        limit = CARRY if opening else "g.posting_date < %s"
        cursor.execute("SELECT COALESCE(SUM(g.debit - g.credit), 0) AS b FROM finance_gl_entries g JOIN finance_vouchers v ON v.id=g.voucher_id"
                       f" WHERE g.account_code=%s AND g.is_cancelled=0 AND {limit}", (account_code, day))
        return Decimal(fetchone(cursor)["b"])
