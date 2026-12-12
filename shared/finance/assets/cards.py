"""资产类别、资产卡片与变动（财务第④期，2026-12-10 用户对照好会计定）.

- 资产类别：超级管理员维护；卡片按类别带出折旧方法、年限、残值率和科目，卡片上可改。
- 卡片：开始使用月早于录入月为原始卡片（期初累计折旧手填，不生成购入凭证），否则为新增卡片。
  没计提过折旧、没有有效凭证的卡片可直接编辑全部内容或删除；之后只能改名称、规格、数量、备注，
  其他改动走“变动”：原值调整（在“变动·生成凭证”生成凭证）、部门/人员/地点/类别、折旧参数。
  变动记在所选月份，不能早于卡片最近一次变动，计提过的月份不能再改原值或折旧参数。
- 清理：先生成当月计提折旧凭证，再清理；清理当即生成凭证（借 1606 净值、借累计折旧，贷 1601 原值）。
  最近一次变动（含清理）在凭证未审核、月份未封账时可撤销，撤销会删除它的凭证。
- 资产生成的凭证（ref_type='fixed_asset'）只能在固定资产页删除，凭证页不能改、删、作废。
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any

from shared.finance.assets.calc import (
    CENT,
    HUNDRED,
    METHODS,
    ZERO,
    accumulated_through,
    cent,
    dep_start,
    is_original_card,
    month_amount,
    months_between,
    theoretical_accumulated,
)
from shared.finance.db import fetchall, fetchone, json_text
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

ASSET_REF = "fixed_asset"
FIXED_ASSET_ACCOUNT = "1601"
CLEARING_ACCOUNT = "1606"
ACCUM_ROOT = "1602"
CHANGE_TYPES = {"add": "新增", "dispose": "清理", "value": "原值调整", "transfer": "部门/人员/地点", "params": "折旧参数调整"}
MAX_CATEGORIES = 100
ASSET_COLUMNS = (
    "a.id, a.code, a.name, a.category_id, c.name AS category_name, c.code AS category_code, a.spec, a.quantity, a.department,"
    " a.user_name, a.location, a.start_date, a.entry_month, a.method, a.original_value, a.months, a.residual_rate,"
    " a.opening_accumulated, a.expense_account, a.accum_account, a.purchase_recorded, a.note, a.status, a.disposed_month,"
    " a.revision, a.created_by, a.updated_by, a.updated_at"
)
SNAPSHOT_FIELDS = ("category_id", "department", "user_name", "location", "method", "original_value", "months", "residual_rate",
                   "expense_account", "accum_account", "status", "disposed_month")
_CARD_FIELDS = {"code", "name", "category_id", "spec", "quantity", "department", "user_name", "location", "start_date", "entry_month",
                "method", "original_value", "months", "residual_rate", "opening_accumulated", "expense_account", "accum_account",
                "purchase_recorded", "note", "expected_revision"}
_DESCRIPTIVE = ("name", "spec", "quantity", "note")
_CATEGORY_FIELDS = {"id", "code", "name", "method", "months", "residual_rate", "expense_account", "accum_account", "sort_order",
                    "is_active", "expected_revision"}


# ---------- parsing ----------
def _text(raw: Any, label: str, limit: int, *, required: bool = False) -> str:
    value = optional_text(raw, label, limit) or ""
    if required and not value:
        raise FinanceValidationError(f"请填写{label}。")
    return value


def _positive_int(raw: Any, label: str, upper: int) -> int:
    if isinstance(raw, bool):
        raise FinanceValidationError(f"{label}无效。")
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        raise FinanceValidationError(f"{label}应为整数。") from None
    if not 1 <= value <= upper:
        raise FinanceValidationError(f"{label}应在 1–{upper} 之间。")
    return value


def _id(raw: Any, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise FinanceValidationError(f"{label}无效。")
    return raw


def _rate(raw: Any) -> Decimal:
    value = parse_amount(raw, "残值率")
    if value >= HUNDRED or value != value.quantize(CENT):
        raise FinanceValidationError("残值率应在 0–100 之间，最多两位小数。")
    return value


def _money(raw: Any, label: str, *, positive: bool = False) -> Decimal:
    value = parse_amount(raw, label)
    if value != cent(value):
        raise FinanceValidationError(f"{label}最多两位小数。")
    if positive and value <= 0:
        raise FinanceValidationError(f"{label}应大于 0。")
    return value


def _method(raw: Any) -> str:
    if raw not in METHODS:
        raise FinanceValidationError("折旧方法只能是年限平均法、双倍余额递减法或不提折旧。")
    return raw


def parse_category(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) - _CATEGORY_FIELDS:
        raise FinanceValidationError("资产类别内容无效。")
    code = _text(payload.get("code"), "类别编码", 16, required=True)
    if not code.isalnum():
        raise FinanceValidationError("类别编码只能用字母和数字。")
    sort_order = payload.get("sort_order", 0)
    is_active = payload.get("is_active", True)
    if isinstance(sort_order, bool) or not isinstance(sort_order, int) or not 0 <= sort_order <= 9999 or not isinstance(is_active, bool):
        raise FinanceValidationError("排序或启用状态无效。")
    return {"code": code, "name": _text(payload.get("name"), "类别名称", 32, required=True), "method": _method(payload.get("method")),
            "months": _positive_int(payload.get("months"), "预计使用月份", 1200), "residual_rate": _rate(payload.get("residual_rate")),
            "expense_account": parse_account_code(payload.get("expense_account")),
            "accum_account": parse_account_code(payload.get("accum_account")), "sort_order": sort_order, "is_active": is_active}


def parse_card(payload: Any, category: dict[str, Any] | None = None) -> dict[str, Any]:
    """A card's fields; method, months, rate and accounts default to the category's."""

    if not isinstance(payload, dict) or set(payload) - _CARD_FIELDS:
        raise FinanceValidationError("资产卡片内容无效。")
    category = category or {}

    def pick(field: str) -> Any:
        value = payload.get(field)
        return category.get(field) if value in (None, "") else value

    purchase_recorded = payload.get("purchase_recorded", False)
    if not isinstance(purchase_recorded, bool):
        raise FinanceValidationError("“已在日记账/凭证里记过”无效。")
    code = _text(payload.get("code"), "资产编码", 16)
    if code and not code.isalnum():
        raise FinanceValidationError("资产编码只能用字母和数字。")
    return {
        "code": code, "name": _text(payload.get("name"), "资产名称", 64, required=True),
        "category_id": _id(payload.get("category_id"), "资产类别"),
        "spec": _text(payload.get("spec"), "规格型号", 64), "quantity": _text(payload.get("quantity"), "数量", 16) or "1",
        "department": _text(payload.get("department"), "使用部门", 64), "user_name": _text(payload.get("user_name"), "使用人", 64),
        "location": _text(payload.get("location"), "存放地点", 64),
        "start_date": parse_date(payload.get("start_date"), "开始使用日期"),
        "entry_month": parse_month(payload.get("entry_month"), "录入期间"),
        "method": _method(pick("method")), "original_value": _money(payload.get("original_value"), "原值", positive=True),
        "months": _positive_int(pick("months"), "预计使用月份", 1200), "residual_rate": _rate(pick("residual_rate")),
        "opening_accumulated": _money(payload.get("opening_accumulated"), "期初累计折旧"),
        "expense_account": parse_account_code(pick("expense_account")), "accum_account": parse_account_code(pick("accum_account")),
        "purchase_recorded": purchase_recorded, "note": _text(payload.get("note"), "备注", 255),
    }


def _snapshot(asset: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for field in SNAPSHOT_FIELDS:
        value = asset.get(field)
        out[field] = format(Decimal(value), "f") if isinstance(value, Decimal) else (int(value) if field in ("category_id", "months") else value)
    return out


def _restore_value(field: str, value: Any) -> Any:
    if field in ("original_value", "residual_rate") and value is not None:
        return Decimal(str(value))
    return value


def _normalize(row: dict[str, Any]) -> dict[str, Any]:
    for field in ("original_value", "residual_rate", "opening_accumulated"):
        row[field] = Decimal(row[field])
    row["months"] = int(row["months"])
    row["id"] = int(row["id"])
    row["category_id"] = int(row["category_id"])
    row["purchase_recorded"] = bool(row["purchase_recorded"])
    if isinstance(row["start_date"], dt.datetime):
        row["start_date"] = row["start_date"].date()
    return row


def _loads(raw: Any) -> Any:
    return json.loads(raw) if isinstance(raw, (str, bytes)) else raw


class AssetsMixin:
    # ---------- shared loaders ----------
    @staticmethod
    def _asset_rows(cursor: Any, asset_id: int | None = None, *, lock: str = "") -> dict[int, dict[str, Any]]:
        where, params = ("WHERE a.id=%s", (asset_id,)) if asset_id is not None else ("", ())
        cursor.execute(f"SELECT {ASSET_COLUMNS} FROM finance_assets a JOIN finance_asset_categories c ON c.id=a.category_id"
                       f" {where} ORDER BY a.code, a.id {lock}", params)
        return {int(row["id"]): _normalize(row) for row in fetchall(cursor)}

    def _asset_row(self, cursor: Any, asset_id: int, *, lock: str = "") -> dict[str, Any]:
        rows = self._asset_rows(cursor, asset_id, lock=lock)
        if asset_id not in rows:
            raise FinanceNotFoundError("资产卡片不存在。", code="ASSET_NOT_FOUND")
        return rows[asset_id]

    @staticmethod
    def _depreciation_records(cursor: Any, asset_id: int | None = None) -> dict[int, dict[str, Decimal]]:
        """Generated depreciation whose voucher is still valid, ``{asset: {month: amount}}``."""

        where, params = (" AND d.asset_id=%s", (asset_id,)) if asset_id is not None else ("", ())
        cursor.execute("SELECT d.asset_id, d.period_month, SUM(d.amount) AS amount FROM finance_asset_depreciation d"
                       " JOIN finance_vouchers v ON v.id=d.voucher_id WHERE v.status='submitted'" + where +
                       " GROUP BY d.asset_id, d.period_month", params)
        records: dict[int, dict[str, Decimal]] = {}
        for row in fetchall(cursor):
            records.setdefault(int(row["asset_id"]), {})[row["period_month"]] = Decimal(row["amount"])
        return records

    @staticmethod
    def _asset_changes(cursor: Any, asset_id: int | None = None, month: str | None = None) -> list[dict[str, Any]]:
        conditions, params = [], []
        if asset_id is not None:
            conditions.append("c.asset_id=%s")
            params.append(asset_id)
        if month is not None:
            conditions.append("c.period_month=%s")
            params.append(month)
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        cursor.execute(
            "SELECT c.id, c.asset_id, c.period_month, c.change_type, c.before_json, c.after_json, c.note, c.voucher_id, c.created_by,"
            " c.created_at, v.voucher_no, v.status AS voucher_status, v.reviewed_at AS voucher_reviewed_at, v.revision AS voucher_revision"
            " FROM finance_asset_changes c LEFT JOIN finance_vouchers v ON v.id=c.voucher_id" + where + " ORDER BY c.id", tuple(params))
        rows = fetchall(cursor)
        for row in rows:
            row["before"] = _loads(row.pop("before_json"))
            row["after"] = _loads(row.pop("after_json"))
            row["voucher_valid"] = row["voucher_status"] == "submitted"
        return rows

    @staticmethod
    def _require_open_month(cursor: Any, month: str, start_month: str | None) -> None:
        if not start_month:
            raise FinanceError("START_MONTH_REQUIRED", "请先在财务设置中设定总账启用月。")
        if month < start_month:
            raise FinanceError("BEFORE_START_MONTH", f"{month} 早于总账启用月 {start_month}。")
        cursor.execute("SELECT status FROM finance_periods WHERE period_month=%s", (month,))
        row = fetchone(cursor)
        if row and row["status"] != "open":
            raise FinanceError("PERIOD_CLOSED", f"{month} 已封账，不能再改。")

    def _asset_accounts_ok(self, cursor: Any, card: dict[str, Any]) -> None:
        cursor.execute("SELECT code, name, root_type, is_group, is_active FROM finance_accounts WHERE code IN (%s, %s)",
                       (card["expense_account"], card["accum_account"]))
        accounts = {row["code"]: row for row in fetchall(cursor)}
        expense = accounts.get(card["expense_account"])
        if expense is None or expense["is_group"] or expense["root_type"] not in ("profit_loss", "cost"):
            raise FinanceValidationError(f"折旧费用科目 {card['expense_account']} 不存在、不是末级或不是费用/成本科目。",
                                         code="ASSET_ACCOUNT_INVALID")
        accum = accounts.get(card["accum_account"])
        if accum is None or accum["is_group"] or not card["accum_account"].startswith(ACCUM_ROOT):
            raise FinanceValidationError(f"累计折旧科目 {card['accum_account']} 应为 1602 累计折旧或其末级下级科目。",
                                         code="ASSET_ACCOUNT_INVALID")

    def _remove_asset_voucher(self, cursor: Any, voucher_id: int, actor: FinanceActor) -> None:
        """Delete an unreviewed asset voucher (GL mirrored out, number freed); a voucher already gone is ignored."""

        voucher = self._voucher_row(cursor, voucher_id, lock="FOR UPDATE")
        if voucher["status"] != "submitted":
            return
        if voucher["reviewed_at"]:
            raise FinanceError("VOUCHER_REVIEWED", f"凭证 {voucher['voucher_no']} 已审核，请先取消审核。")
        self._reverse_gl(cursor, voucher, actor, "删除")
        cursor.execute("UPDATE finance_vouchers SET status='deleted', voucher_no=NULL, deleted_by=%s, deleted_at=CURRENT_TIMESTAMP(6),"
                       " revision=revision+1 WHERE id=%s", (actor.label, voucher_id))

    def _post_asset_voucher(self, cursor: Any, change_id: int, posting_date: dt.date, summary: str,
                            lines: list[tuple[str, Decimal, Decimal, int | None]], request_id: str, actor: FinanceActor) -> dict[str, Any]:
        rows = []
        for number, (code, debit, credit, party_id) in enumerate(lines, start=1):
            rows.append({"line_no": number, "account_code": code, "debit": debit, "credit": credit, "party_id": party_id,
                         "summary": summary, "site_code": None, "source_id": None, "business_line": None, "fee_level": None,
                         "waybill_no": None})
        voucher = {"voucher_type": "asset", "posting_date": posting_date, "period_month": month_of(posting_date), "summary": summary,
                   "attachment_count": 0, "lines": rows, "post": True}
        self._require_not_before_start(cursor, voucher)
        self._require_known_accounts(cursor, voucher)
        voucher_id = self._insert_draft(cursor, voucher, request_id, actor, ref_type=ASSET_REF, ref_id=f"change:{change_id}")
        posted = self._submit_in_tx(cursor, voucher_id, actor)
        cursor.execute("UPDATE finance_asset_changes SET voucher_id=%s WHERE id=%s", (voucher_id, change_id))
        return posted

    @staticmethod
    def _posting_date(raw: Any, month: str) -> dt.date:
        _, end = month_bounds(month)
        if raw in (None, ""):
            return end
        day = parse_date(raw, "凭证日期")
        if month_of(day) != month:
            raise FinanceValidationError(f"凭证日期要在 {month} 内。")
        return day

    # ---------- categories ----------
    def list_asset_categories(self) -> list[dict[str, Any]]:
        def work(cursor: Any) -> list[dict[str, Any]]:
            cursor.execute("SELECT c.id, c.code, c.name, c.method, c.months, c.residual_rate, c.expense_account, e.name AS expense_name,"
                           " c.accum_account, m.name AS accum_name, c.sort_order, c.is_active, c.revision, c.updated_by,"
                           " (SELECT COUNT(*) FROM finance_assets a WHERE a.category_id=c.id) AS used"
                           " FROM finance_asset_categories c JOIN finance_accounts e ON e.code=c.expense_account"
                           " JOIN finance_accounts m ON m.code=c.accum_account ORDER BY c.sort_order, c.code")
            return [{"id": int(r["id"]), "code": r["code"], "name": r["name"], "method": r["method"], "method_text": METHODS[r["method"]],
                     "months": int(r["months"]), "residual_rate": f"{Decimal(r['residual_rate']):.2f}",
                     "expense_account": r["expense_account"], "expense_name": r["expense_name"], "accum_account": r["accum_account"],
                     "accum_name": r["accum_name"], "sort_order": int(r["sort_order"]), "is_active": bool(r["is_active"]),
                     "revision": int(r["revision"]), "used": int(r["used"]), "updated_by": r["updated_by"]} for r in fetchall(cursor)]

        return self._read(work)

    def save_asset_category(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "资产类别只有超级管理员可以修改。", http_status=403)
        payload = payload if isinstance(payload, dict) else {}
        category_id = payload.get("id")
        if category_id is not None:
            _id(category_id, "类别编号")
        revision = expected_revision(payload.get("expected_revision")) if category_id else None
        category = parse_category(payload)

        def work(cursor: Any) -> dict[str, Any]:
            self._asset_accounts_ok(cursor, category)
            cursor.execute("SELECT id, code, name FROM finance_asset_categories WHERE (code=%s OR name=%s) AND id<>%s",
                           (category["code"], category["name"], category_id or 0))
            for row in fetchall(cursor):
                raise FinanceValidationError(f"类别编码 {row['code']} 已被使用。" if row["code"] == category["code"] else "已有同名资产类别。",
                                             code="ASSET_CATEGORY_TAKEN")
            values = (category["code"], category["name"], category["method"], category["months"], format(category["residual_rate"], "f"),
                      category["expense_account"], category["accum_account"], category["sort_order"], int(category["is_active"]), actor.label)
            if category_id is None:
                cursor.execute("SELECT COUNT(*) AS n FROM finance_asset_categories")
                if int(fetchone(cursor)["n"]) >= MAX_CATEGORIES:
                    raise FinanceError("ASSET_CATEGORY_LIMIT", f"资产类别最多 {MAX_CATEGORIES} 个。")
                cursor.execute("INSERT INTO finance_asset_categories (code, name, method, months, residual_rate, expense_account,"
                               " accum_account, sort_order, is_active, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", values)
                return {"id": int(cursor.lastrowid)}
            cursor.execute("SELECT revision FROM finance_asset_categories WHERE id=%s FOR UPDATE", (category_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("资产类别不存在。", code="ASSET_CATEGORY_NOT_FOUND")
            if int(row["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "类别已被他人修改，请刷新后重试。")
            cursor.execute("UPDATE finance_asset_categories SET code=%s, name=%s, method=%s, months=%s, residual_rate=%s, expense_account=%s,"
                           " accum_account=%s, sort_order=%s, is_active=%s, updated_by=%s, revision=revision+1 WHERE id=%s",
                           (*values, category_id))
            return {"id": category_id}

        return self._write(request_id=request_id, action="asset_category.save", target_type="asset_category",
                           target_id=category_id or "new", payload={**payload, "residual_rate": format(category["residual_rate"], "f")},
                           actor=actor, work=work)

    def delete_asset_category(self, category_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "资产类别只有超级管理员可以删除。", http_status=403)
        category_id = int(category_id)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT revision FROM finance_asset_categories WHERE id=%s FOR UPDATE", (category_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("资产类别不存在。", code="ASSET_CATEGORY_NOT_FOUND")
            if int(row["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "类别已被他人修改，请刷新后重试。")
            cursor.execute("SELECT COUNT(*) AS n FROM finance_assets WHERE category_id=%s", (category_id,))
            if int(fetchone(cursor)["n"]):
                raise FinanceError("ASSET_CATEGORY_USED", "已有卡片用这个类别，不能删除，不用时可以停用。")
            cursor.execute("DELETE FROM finance_asset_categories WHERE id=%s", (category_id,))
            return {"id": category_id, "deleted": True}

        return self._write(request_id=request_id, action="asset_category.delete", target_type="asset_category", target_id=category_id,
                           payload={"expected_revision": revision}, actor=actor, work=work)

    # ---------- cards ----------
    @staticmethod
    def _category(cursor: Any, category_id: int, *, active: bool) -> dict[str, Any]:
        cursor.execute("SELECT id, method, months, residual_rate, expense_account, accum_account, is_active FROM finance_asset_categories"
                       " WHERE id=%s FOR SHARE", (category_id,))
        row = fetchone(cursor)
        if row is None or (active and not row["is_active"]):
            raise FinanceValidationError("资产类别不存在或已停用。", code="ASSET_CATEGORY_NOT_FOUND")
        return row

    def _check_card(self, cursor: Any, card: dict[str, Any], start_month: str | None) -> None:
        self._require_open_month(cursor, card["entry_month"], start_month)
        self._asset_accounts_ok(cursor, card)
        if month_of(card["start_date"]) > card["entry_month"]:
            raise FinanceValidationError("开始使用日期不能晚于录入期间。", code="ASSET_START_AFTER_ENTRY")
        if is_original_card(card):
            if card["opening_accumulated"] > card["original_value"]:
                raise FinanceValidationError("期初累计折旧不能大于原值。", code="ASSET_OPENING_TOO_LARGE")
            card["purchase_recorded"] = True
        elif card["opening_accumulated"]:
            raise FinanceValidationError("本期新增的资产没有期初累计折旧。", code="ASSET_OPENING_NOT_ALLOWED")

    @staticmethod
    def _next_asset_code(cursor: Any) -> str:
        cursor.execute("SELECT code FROM finance_assets FOR UPDATE")
        numbers = [int(row["code"]) for row in fetchall(cursor) if row["code"].isdigit()]
        return f"{(max(numbers) + 1) if numbers else 1:06d}"

    @staticmethod
    def _require_unique_code(cursor: Any, code: str, asset_id: int) -> None:
        cursor.execute("SELECT id FROM finance_assets WHERE code=%s AND id<>%s", (code, asset_id))
        if fetchone(cursor):
            raise FinanceValidationError(f"资产编码 {code} 已被使用。", code="ASSET_CODE_TAKEN")

    def opening_hint(self, payload: Any) -> dict[str, Any]:
        """期初累计折旧的参考值：按卡片从开始使用到录入前一个月理论应提."""

        if not isinstance(payload, dict):
            raise FinanceValidationError("请求内容无效。")
        card = {"start_date": parse_date(payload.get("start_date"), "开始使用日期"),
                "entry_month": parse_month(payload.get("entry_month"), "录入期间"), "method": _method(payload.get("method")),
                "original_value": _money(payload.get("original_value"), "原值", positive=True),
                "months": _positive_int(payload.get("months"), "预计使用月份", 1200), "residual_rate": _rate(payload.get("residual_rate"))}
        used = max(0, months_between(dep_start(card["start_date"]), card["entry_month"]))
        return {"months_used": min(used, card["months"]), "accumulated": amount_text(theoretical_accumulated(card, used))}

    def _insert_asset_card(self, cursor, card, actor):
        cursor.execute(
            "INSERT INTO finance_assets (code, name, category_id, spec, quantity, department, user_name, location, start_date, entry_month,"
            " method, original_value, months, residual_rate, opening_accumulated, expense_account, accum_account, purchase_recorded,"
            " note, created_by, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (card["code"], card["name"], card["category_id"], card["spec"], card["quantity"], card["department"], card["user_name"],
             card["location"], card["start_date"], card["entry_month"], card["method"], format(card["original_value"], "f"), card["months"],
             format(card["residual_rate"], "f"), format(card["opening_accumulated"], "f"), card["expense_account"], card["accum_account"],
             int(card["purchase_recorded"]), card["note"], actor.label, actor.label))
        asset_id = int(cursor.lastrowid)
        asset = self._asset_row(cursor, asset_id)
        cursor.execute("INSERT INTO finance_asset_changes (asset_id, period_month, change_type, after_json, created_by)"
                       " VALUES (%s, %s, 'add', %s, %s)", (asset_id, card["entry_month"], json_text(_snapshot(asset)), actor.label))
        return asset_id

    def create_asset(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not isinstance(payload, dict) or "expected_revision" in payload:
            raise FinanceValidationError("新建卡片的请求内容无效。")

        def work(cursor: Any) -> dict[str, Any]:
            settings = self._load_settings(cursor, lock="FOR SHARE")
            category = self._category(cursor, _id(payload.get("category_id"), "资产类别"), active=True)
            card = parse_card(payload, category)
            self._check_card(cursor, card, settings["start_month"])
            card["code"] = card["code"] or self._next_asset_code(cursor)
            self._require_unique_code(cursor, card["code"], 0)
            asset_id = self._insert_asset_card(cursor, card, actor)
            return self._asset_detail(cursor, asset_id)

        return self._write(request_id=request_id, action="asset.create", target_type="asset", target_id="new", payload=payload,
                           actor=actor, work=work)

    def _asset_fresh(self, cursor: Any, asset_id: int) -> bool:
        """No generated depreciation, no valid voucher and no change but 新增: every field may still change."""

        if self._depreciation_records(cursor, asset_id).get(asset_id):
            return False
        changes = self._asset_changes(cursor, asset_id)
        return all(c["change_type"] == "add" and not c["voucher_valid"] for c in changes)

    def update_asset(self, asset_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        asset_id = int(asset_id)
        if not isinstance(payload, dict):
            raise FinanceValidationError("卡片内容无效。")
        revision = expected_revision(payload.get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            settings = self._load_settings(cursor, lock="FOR SHARE")
            current = self._asset_row(cursor, asset_id, lock="FOR UPDATE")
            if current["revision"] != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "卡片已被他人修改，请刷新后重试。")
            if self._asset_fresh(cursor, asset_id):
                category = self._category(cursor, _id(payload.get("category_id"), "资产类别"), active=False)
                card = parse_card({k: v for k, v in payload.items() if k != "expected_revision"}, category)
                self._require_open_month(cursor, current["entry_month"], settings["start_month"])
                self._check_card(cursor, card, settings["start_month"])
                card["code"] = card["code"] or current["code"]
                self._require_unique_code(cursor, card["code"], asset_id)
                cursor.execute(
                    "UPDATE finance_assets SET code=%s, name=%s, category_id=%s, spec=%s, quantity=%s, department=%s, user_name=%s,"
                    " location=%s, start_date=%s, entry_month=%s, method=%s, original_value=%s, months=%s, residual_rate=%s,"
                    " opening_accumulated=%s, expense_account=%s, accum_account=%s, purchase_recorded=%s, note=%s, updated_by=%s,"
                    " revision=revision+1 WHERE id=%s",
                    (card["code"], card["name"], card["category_id"], card["spec"], card["quantity"], card["department"], card["user_name"],
                     card["location"], card["start_date"], card["entry_month"], card["method"], format(card["original_value"], "f"),
                     card["months"], format(card["residual_rate"], "f"), format(card["opening_accumulated"], "f"), card["expense_account"],
                     card["accum_account"], int(card["purchase_recorded"]), card["note"], actor.label, asset_id))
                updated = self._asset_row(cursor, asset_id)
                cursor.execute("UPDATE finance_asset_changes SET period_month=%s, after_json=%s WHERE asset_id=%s AND change_type='add'",
                               (card["entry_month"], json_text(_snapshot(updated)), asset_id))
            else:
                if set(payload) - {"expected_revision", *_DESCRIPTIVE}:
                    raise FinanceError("ASSET_LOCKED", "这张卡片已计提折旧或生成过凭证，原值、科目、部门等请用“变动”修改。")
                values = {"name": _text(payload.get("name", current["name"]), "资产名称", 64, required=True),
                          "spec": _text(payload.get("spec", current["spec"]), "规格型号", 64),
                          "quantity": _text(payload.get("quantity", current["quantity"]), "数量", 16) or "1",
                          "note": _text(payload.get("note", current["note"]), "备注", 255)}
                cursor.execute("UPDATE finance_assets SET name=%s, spec=%s, quantity=%s, note=%s, updated_by=%s, revision=revision+1"
                               " WHERE id=%s", (values["name"], values["spec"], values["quantity"], values["note"], actor.label, asset_id))
            return self._asset_detail(cursor, asset_id)

        return self._write(request_id=request_id, action="asset.update", target_type="asset", target_id=asset_id, payload=payload,
                           actor=actor, work=work)

    def delete_asset(self, asset_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        asset_id = int(asset_id)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            settings = self._load_settings(cursor, lock="FOR SHARE")
            current = self._asset_row(cursor, asset_id, lock="FOR UPDATE")
            if current["revision"] != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "卡片已被他人修改，请刷新后重试。")
            if not self._asset_fresh(cursor, asset_id):
                raise FinanceError("ASSET_IN_USE", "这张卡片已计提折旧、做过变动或生成过凭证，不能删除；不用了请做“清理”。")
            self._require_open_month(cursor, current["entry_month"], settings["start_month"])
            cursor.execute("DELETE FROM finance_asset_depreciation WHERE asset_id=%s", (asset_id,))
            cursor.execute("DELETE FROM finance_asset_changes WHERE asset_id=%s", (asset_id,))
            cursor.execute("DELETE FROM finance_assets WHERE id=%s", (asset_id,))
            return {"id": asset_id, "deleted": True, "code": current["code"]}

        return self._write(request_id=request_id, action="asset.delete", target_type="asset", target_id=asset_id,
                           payload={"expected_revision": revision}, actor=actor, work=work)

    # ---------- changes ----------
    def _change_guard(self, cursor: Any, asset: dict[str, Any], month: str, start_month: str | None, *, affects_depreciation: bool) -> None:
        self._require_open_month(cursor, month, start_month)
        if asset["status"] != "in_use":
            raise FinanceError("ASSET_DISPOSED", "资产已清理，不能再变动。")
        if month < asset["entry_month"]:
            raise FinanceValidationError(f"变动月份不能早于录入期间 {asset['entry_month']}。")
        latest = max((c["period_month"] for c in self._asset_changes(cursor, asset["id"])), default=asset["entry_month"])
        if month < latest:
            raise FinanceValidationError(f"变动月份不能早于这张卡片最近一次变动的月份 {latest}。", code="ASSET_CHANGE_ORDER")
        if affects_depreciation:
            records = self._depreciation_records(cursor, asset["id"]).get(asset["id"], {})
            done = sorted(m for m in records if m >= month)
            if done:
                raise FinanceError("ASSET_DEPRECIATED", f"{done[0]} 的折旧已生成，原值或折旧参数要在之后的月份变动，"
                                   "或先在凭证页删除那张计提折旧凭证。")

    def change_asset(self, asset_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """原值调整 / 部门人员地点 / 折旧参数调整（原值调整的凭证在“变动·生成凭证”里生成）."""

        asset_id = int(asset_id)
        if not isinstance(payload, dict):
            raise FinanceValidationError("变动内容无效。")
        revision = expected_revision(payload.get("expected_revision"))
        change_type = payload.get("type")
        allowed = {"value": {"original_value"}, "transfer": {"category_id", "department", "user_name", "location"},
                   "params": {"method", "months", "residual_rate", "expense_account", "accum_account"}}
        if change_type not in allowed or set(payload) - {"type", "month", "note", "expected_revision", *allowed[change_type]}:
            raise FinanceValidationError("变动类型或内容无效。", code="ASSET_CHANGE_INVALID")
        month = parse_month(payload.get("month"), "变动月份")
        note = _text(payload.get("note"), "变动说明", 255)

        def work(cursor: Any) -> dict[str, Any]:
            settings = self._load_settings(cursor, lock="FOR SHARE")
            asset = self._asset_row(cursor, asset_id, lock="FOR UPDATE")
            if asset["revision"] != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "卡片已被他人修改，请刷新后重试。")
            self._change_guard(cursor, asset, month, settings["start_month"], affects_depreciation=change_type != "transfer")
            before = _snapshot(asset)
            updates: dict[str, Any] = {}
            if change_type == "value":
                value = _money(payload.get("original_value"), "调整后原值", positive=True)
                records = self._depreciation_records(cursor, asset_id).get(asset_id, {})
                if value == asset["original_value"]:
                    raise FinanceValidationError("调整后原值与现在相同。")
                if value < accumulated_through(asset, month, records):
                    raise FinanceValidationError("调整后原值不能小于已提累计折旧。")
                updates["original_value"] = value
            elif change_type == "transfer":
                category_id = _id(payload.get("category_id", asset["category_id"]), "资产类别")
                if category_id != asset["category_id"]:
                    self._category(cursor, category_id, active=True)
                updates = {"category_id": category_id,
                           "department": _text(payload.get("department", asset["department"]), "使用部门", 64),
                           "user_name": _text(payload.get("user_name", asset["user_name"]), "使用人", 64),
                           "location": _text(payload.get("location", asset["location"]), "存放地点", 64)}
            else:
                updates = {"method": _method(payload.get("method", asset["method"])),
                           "months": _positive_int(payload.get("months", asset["months"]), "预计使用月份", 1200),
                           "residual_rate": _rate(payload.get("residual_rate", asset["residual_rate"])),
                           "expense_account": parse_account_code(payload.get("expense_account", asset["expense_account"])),
                           "accum_account": parse_account_code(payload.get("accum_account", asset["accum_account"]))}
                self._asset_accounts_ok(cursor, updates)
                if updates["accum_account"] != asset["accum_account"] and (
                        Decimal(asset["opening_accumulated"]) or self._depreciation_records(cursor, asset_id).get(asset_id)):
                    raise FinanceError("ASSET_ACCUM_ACCOUNT_LOCKED", "已有累计折旧的卡片不能换累计折旧科目。")
            if all(str(updates[k]) == str(asset[k]) for k in updates):
                raise FinanceValidationError("没有改动。")
            assignments = ", ".join(f"{k}=%s" for k in updates)
            cursor.execute(f"UPDATE finance_assets SET {assignments}, updated_by=%s, revision=revision+1 WHERE id=%s",
                           (*[format(v, "f") if isinstance(v, Decimal) else v for v in updates.values()], actor.label, asset_id))
            after = _snapshot(self._asset_row(cursor, asset_id))
            cursor.execute("INSERT INTO finance_asset_changes (asset_id, period_month, change_type, before_json, after_json, note, created_by)"
                           " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                           (asset_id, month, change_type, json_text(before), json_text(after), note, actor.label))
            return self._asset_detail(cursor, asset_id)

        return self._write(request_id=request_id, action="asset.change", target_type="asset", target_id=asset_id, payload=payload,
                           actor=actor, work=work)

    def dispose_asset(self, asset_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """清理：当月折旧要先生成；当即生成清理凭证（借 1606 净值、借累计折旧，贷 1601 原值）."""

        asset_id = int(asset_id)
        if not isinstance(payload, dict) or set(payload) - {"month", "posting_date", "note", "expected_revision"}:
            raise FinanceValidationError("清理内容无效。")
        revision = expected_revision(payload.get("expected_revision"))
        month = parse_month(payload.get("month"), "清理月份")
        posting_date = self._posting_date(payload.get("posting_date"), month)
        note = _text(payload.get("note"), "清理说明", 255)
        request_id_value = parse_request_id(request_id)

        def work(cursor: Any) -> dict[str, Any]:
            settings = self._load_settings(cursor, lock="FOR SHARE")
            asset = self._asset_row(cursor, asset_id, lock="FOR UPDATE")
            if asset["revision"] != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "卡片已被他人修改，请刷新后重试。")
            self._change_guard(cursor, asset, month, settings["start_month"], affects_depreciation=False)
            records = self._depreciation_records(cursor, asset_id).get(asset_id, {})
            due = month_amount(asset, month, {m: v for m, v in records.items() if m != month}) - records.get(month, ZERO)
            if due:
                raise FinanceError("ASSET_DEPRECIATION_PENDING", f"本月还有折旧 {due:.2f} 没生成，请先在“期末结转”生成 {month} 的计提折旧凭证再清理。")
            if any(m > month for m in records):
                raise FinanceError("ASSET_DEPRECIATED", "清理月份之后还有已生成的折旧，请检查月份。")
            before = _snapshot(asset)
            original = asset["original_value"]
            accumulated = accumulated_through(asset, month, records)
            cursor.execute("UPDATE finance_assets SET status='disposed', disposed_month=%s, updated_by=%s, revision=revision+1 WHERE id=%s",
                           (month, actor.label, asset_id))
            after = _snapshot(self._asset_row(cursor, asset_id))
            after.update({"accumulated": format(accumulated, "f"), "net_value": format(original - accumulated, "f")})
            cursor.execute("INSERT INTO finance_asset_changes (asset_id, period_month, change_type, before_json, after_json, note, created_by)"
                           " VALUES (%s, %s, 'dispose', %s, %s, %s, %s)", (asset_id, month, json_text(before), json_text(after), note, actor.label))
            change_id = int(cursor.lastrowid)
            lines = []
            if original - accumulated:
                lines.append((CLEARING_ACCOUNT, original - accumulated, ZERO, None))
            if accumulated:
                lines.append((asset["accum_account"], accumulated, ZERO, None))
            lines.append((FIXED_ASSET_ACCOUNT, ZERO, original, None))
            self._post_asset_voucher(cursor, change_id, posting_date, f"清理固定资产 {asset['code']} {asset['name']}"[:255], lines,
                                     request_id_value, actor)
            return self._asset_detail(cursor, asset_id)

        return self._write(request_id=request_id_value, action="asset.dispose", target_type="asset", target_id=asset_id,
                           payload={**payload, "posting_date": posting_date.isoformat()}, actor=actor, work=work)

    def undo_asset_change(self, asset_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """撤销这张卡片最近一次变动（含清理）；它的凭证要未审核，会一并删除."""

        asset_id = int(asset_id)
        payload = payload or {}
        revision = expected_revision(payload.get("expected_revision"))
        change_id = _id(payload.get("change_id"), "变动记录")

        def work(cursor: Any) -> dict[str, Any]:
            settings = self._load_settings(cursor, lock="FOR SHARE")
            asset = self._asset_row(cursor, asset_id, lock="FOR UPDATE")
            if asset["revision"] != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "卡片已被他人修改，请刷新后重试。")
            changes = self._asset_changes(cursor, asset_id)
            latest = changes[-1] if changes else None
            if latest is None or latest["change_type"] == "add":
                raise FinanceError("ASSET_NO_CHANGE", "这张卡片没有可撤销的变动。")
            if int(latest["id"]) != change_id:
                raise FinanceError("ASSET_CHANGE_NOT_LATEST", "只能撤销这张卡片最近一次变动，请先撤销之后的变动。")
            self._require_open_month(cursor, latest["period_month"], settings["start_month"])
            if latest["change_type"] in ("value", "params"):
                cursor.execute("SELECT COUNT(*) AS n FROM finance_asset_depreciation d JOIN finance_vouchers v ON v.id=d.voucher_id"
                               " WHERE v.status='submitted' AND d.asset_id=%s AND d.created_at > %s", (asset_id, latest["created_at"]))
                if int(fetchone(cursor)["n"]):
                    raise FinanceError("ASSET_DEPRECIATED", "这次变动之后已生成过折旧，请先删除那张计提折旧凭证。")
            if latest["voucher_valid"]:
                self._remove_asset_voucher(cursor, int(latest["voucher_id"]), actor)
            before = latest["before"] or {}
            fields = [f for f in SNAPSHOT_FIELDS if f in before]
            assignments = ", ".join(f"{f}=%s" for f in fields)
            cursor.execute(f"UPDATE finance_assets SET {assignments}, updated_by=%s, revision=revision+1 WHERE id=%s",
                           (*[_restore_value(f, before[f]) for f in fields], actor.label, asset_id))
            cursor.execute("DELETE FROM finance_asset_changes WHERE id=%s", (int(latest["id"]),))
            return self._asset_detail(cursor, asset_id)

        return self._write(request_id=request_id, action="asset.undo_change", target_type="asset", target_id=asset_id,
                           payload={"expected_revision": revision, "change_id": change_id}, actor=actor, work=work)

    # ---------- 变动·生成凭证 ----------
    def list_asset_changes(self, month: Any) -> dict[str, Any]:
        month = parse_month(month)

        def work(cursor: Any) -> dict[str, Any]:
            assets = self._asset_rows(cursor)
            cursor.execute("SELECT asset_id, MAX(id) AS latest FROM finance_asset_changes GROUP BY asset_id")
            latest = {int(r["asset_id"]): int(r["latest"]) for r in fetchall(cursor)}
            rows = []
            for change in self._asset_changes(cursor, month=month):
                asset = assets.get(int(change["asset_id"]))
                if asset is None:
                    continue
                view = self._change_view(change, asset)
                view["can_undo"] = (latest.get(asset["id"]) == view["id"] and change["change_type"] != "add"
                                    and not (view["voucher"] and view["voucher"]["reviewed"]))
                rows.append(view)
            return {"month": month, "changes": rows}

        return self._read(work)

    @staticmethod
    def _change_amount(change: dict[str, Any], asset: dict[str, Any]) -> Decimal | None:
        """The amount a voucher of this change carries (None: this change makes no voucher here)."""

        if change["change_type"] == "add":
            if asset["purchase_recorded"]:
                return None
            return Decimal(change["after"]["original_value"])
        if change["change_type"] == "value":
            return Decimal(change["after"]["original_value"]) - Decimal(change["before"]["original_value"])
        if change["change_type"] == "dispose":
            return Decimal(change["before"]["original_value"])
        return None

    def _change_view(self, change: dict[str, Any], asset: dict[str, Any]) -> dict[str, Any]:
        amount = self._change_amount(change, asset)
        reason = ""
        if change["change_type"] == "add" and asset["purchase_recorded"]:
            reason = "原始卡片的购入在期初余额里" if is_original_card(asset) else "已在日记账/凭证里记过"
        elif amount is None:
            reason = "这类变动不生成凭证"
        voucher = None
        if change["voucher_valid"]:
            voucher = {"id": int(change["voucher_id"]), "voucher_no": change["voucher_no"], "reviewed": bool(change["voucher_reviewed_at"])}
        return {"id": int(change["id"]), "asset_id": asset["id"], "asset_code": asset["code"], "asset_name": asset["name"],
                "asset_revision": asset["revision"], "period_month": change["period_month"], "change_type": change["change_type"],
                "change_text": CHANGE_TYPES[change["change_type"]], "before": change["before"], "after": change["after"],
                "note": change["note"], "amount": amount_text(abs(amount)) if amount is not None else None,
                "direction": ("increase" if amount >= 0 else "decrease") if amount is not None else None,
                "voucher": voucher, "can_generate": amount is not None and amount != 0 and voucher is None and change["change_type"] != "dispose",
                "can_remove": bool(voucher and not voucher["reviewed"] and change["change_type"] in ("add", "value")),
                "no_voucher_reason": reason, "created_by": change["created_by"],
                "created_at": change["created_at"].isoformat(sep=" ", timespec="seconds")}

    def generate_asset_voucher(self, change_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """新增（购入）或原值调整的凭证：借/贷 1601，对方科目由人选."""

        change_id = int(change_id)
        if not isinstance(payload, dict) or set(payload) - {"counter_account", "party_id", "posting_date", "summary"}:
            raise FinanceValidationError("生成凭证的请求内容无效。")
        counter = parse_account_code(payload.get("counter_account"))
        if counter.startswith(FIXED_ASSET_ACCOUNT):
            raise FinanceValidationError("对方科目不能是固定资产。")
        party_id = payload.get("party_id")
        if party_id not in (None, ""):
            party_id = _id(party_id, "往来单位")
        else:
            party_id = None
        summary_raw = _text(payload.get("summary"), "摘要", 255)
        request_id_value = parse_request_id(request_id)

        def work(cursor: Any) -> dict[str, Any]:
            settings = self._load_settings(cursor, lock="FOR SHARE")
            cursor.execute("SELECT asset_id FROM finance_asset_changes WHERE id=%s", (change_id,))
            found = fetchone(cursor)
            if found is None:
                raise FinanceNotFoundError("变动记录不存在。", code="ASSET_CHANGE_NOT_FOUND")
            asset = self._asset_row(cursor, int(found["asset_id"]), lock="FOR UPDATE")
            change = next(c for c in self._asset_changes(cursor, asset["id"]) if int(c["id"]) == change_id)
            view = self._change_view(change, asset)
            if not view["can_generate"]:
                raise FinanceError("ASSET_VOUCHER_NOT_ALLOWED", "这条变动不用生成凭证或已经生成过。" + (f"（{view['no_voucher_reason']}）"
                                                                                                    if view["no_voucher_reason"] else ""))
            month = change["period_month"]
            self._require_open_month(cursor, month, settings["start_month"])
            posting_date = self._posting_date(payload.get("posting_date"), month)
            amount = self._change_amount(change, asset)
            label = "购入" if change["change_type"] == "add" else "原值调整"
            summary = summary_raw or f"{label}固定资产 {asset['code']} {asset['name']}"[:255]
            if amount > 0:
                lines = [(FIXED_ASSET_ACCOUNT, amount, ZERO, None), (counter, ZERO, amount, party_id)]
            else:
                lines = [(counter, -amount, ZERO, party_id), (FIXED_ASSET_ACCOUNT, ZERO, -amount, None)]
            return self._post_asset_voucher(cursor, change_id, posting_date, summary, lines, request_id_value, actor)

        return self._write(request_id=request_id_value, action="asset.voucher", target_type="asset_change", target_id=change_id,
                           payload=payload, actor=actor, work=work)

    def remove_asset_voucher(self, change_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        change_id = int(change_id)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            self._load_settings(cursor, lock="FOR SHARE")
            cursor.execute("SELECT c.asset_id, c.change_type, c.voucher_id, v.revision FROM finance_asset_changes c"
                           " LEFT JOIN finance_vouchers v ON v.id=c.voucher_id WHERE c.id=%s FOR UPDATE", (change_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("变动记录不存在。", code="ASSET_CHANGE_NOT_FOUND")
            if row["change_type"] not in ("add", "value") or not row["voucher_id"]:
                raise FinanceError("ASSET_VOUCHER_NOT_ALLOWED", "清理凭证请用“撤销清理”，这条变动没有可删除的凭证。")
            if int(row["revision"] or 0) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "凭证已被他人修改，请刷新后重试。")
            self._remove_asset_voucher(cursor, int(row["voucher_id"]), actor)
            cursor.execute("UPDATE finance_asset_changes SET voucher_id=NULL WHERE id=%s", (change_id,))
            return {"id": change_id, "voucher_removed": True}

        return self._write(request_id=request_id, action="asset.voucher_remove", target_type="asset_change", target_id=change_id,
                           payload={"expected_revision": revision}, actor=actor, work=work)
