"""工资的基础资料（财务第⑤期，2026-12-10）：部门、工资项目、社保公积金、工资科目、员工.

- 部门、工资项目、社保公积金和工资科目只有超级管理员可以改；员工有“财务”可操作即可维护。
- 部门选工资费用科目和社保费用科目（损益或成本类末级），可挂一个网点（计提工资时分录带上该网点）。
- 工资项目分税前加项、税前减项、税后减项；税后减项要选贷方科目（发放时贷记）。用过的项目不能删，可停用。
- 社保公积金七项固定（迁移 107 预置），只改统一基数、公司/个人比例（0–100，最多 4 位小数）和是否缴纳；比例为空不计算。
- 员工工号自动 000001 起；不存身份证号、银行账号（不报税、不代发）。进过工资表的员工不能删，可填离职月份。
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.models import (
    FinanceActor,
    expected_revision,
    optional_text,
    parse_account_code,
    parse_amount,
    parse_month,
)
from shared.finance.payroll.calc import CENT, HUNDRED, ITEM_KINDS, text

SETTINGS_FIELDS = {"wage_payable": "应付工资科目", "social_payable": "应付社会保险费科目", "fund_payable": "应付住房公积金科目",
                   "withheld_account": "代扣个人社保公积金科目", "tax_account": "应交个人所得税科目"}
OPENING_FIELDS = ("income", "months", "social", "special", "tax")
MAX_DEPARTMENTS = 100
MAX_ITEMS = 50
MAX_EMPLOYEES = 2000
_DEPARTMENT_FIELDS = {"id", "code", "name", "wage_account", "social_account", "site_code", "sort_order", "is_active", "expected_revision"}
_ITEM_FIELDS = {"id", "name", "kind", "account_code", "sort_order", "is_active", "expected_revision"}
_EMPLOYEE_FIELDS = {"code", "name", "department_id", "join_month", "leave_month", "social_enabled", "social_base", "fund_base",
                    "special_deduction", "opening", "note", "expected_revision"}


def _text(raw: Any, label: str, limit: int, *, required: bool = False) -> str:
    value = optional_text(raw, label, limit) or ""
    if required and not value:
        raise FinanceValidationError(f"请填写{label}。")
    return value


def _sort_active(payload: dict[str, Any]) -> tuple[int, bool]:
    sort_order = payload.get("sort_order", 0)
    is_active = payload.get("is_active", True)
    if isinstance(sort_order, bool) or not isinstance(sort_order, int) or not 0 <= sort_order <= 9999 or not isinstance(is_active, bool):
        raise FinanceValidationError("排序或启用状态无效。")
    return sort_order, is_active


def _money(raw: Any, label: str) -> Decimal:
    value = parse_amount(raw, label)
    if value != value.quantize(CENT):
        raise FinanceValidationError(f"{label}最多两位小数。")
    return value


def _optional_money(raw: Any, label: str) -> Decimal | None:
    return None if raw in (None, "") else _money(raw, label)


def _rate(raw: Any, label: str) -> Decimal | None:
    if raw in (None, ""):
        return None
    value = parse_amount(raw, label)
    if value > HUNDRED:
        raise FinanceValidationError(f"{label}应在 0–100 之间。")
    return value


def _id(raw: Any, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise FinanceValidationError(f"{label}无效。")
    return raw


def _loads(raw: Any) -> Any:
    return json.loads(raw) if isinstance(raw, (str, bytes)) else raw


def parse_opening(raw: Any) -> dict[str, Any] | None:
    """本年启用前累计：``{year, income, months, social, special, tax}``；全为空时视为没有."""

    if raw in (None, {}):
        return None
    if not isinstance(raw, dict) or set(raw) - {"year", *OPENING_FIELDS}:
        raise FinanceValidationError("启用前累计内容无效。")
    year = raw.get("year")
    if isinstance(year, bool) or not isinstance(year, int) or not 2000 <= year <= 2100:
        raise FinanceValidationError("启用前累计的年份无效。")
    months = raw.get("months", 0)
    if isinstance(months, bool) or not isinstance(months, int) or not 0 <= months <= 11:
        raise FinanceValidationError("启用前已领薪月数应在 0–11 之间。")
    out = {"year": year, "months": months}
    for field, label in (("income", "启用前累计收入"), ("social", "启用前累计个人社保公积金"), ("special", "启用前累计专项附加扣除"),
                         ("tax", "启用前已预扣个税")):
        out[field] = text(_money(raw.get(field), label))
    return out


class PayrollSetupMixin:
    # ---------- shared loaders ----------
    @staticmethod
    def _payroll_settings(cursor: Any, *, lock: str = "") -> dict[str, Any]:
        cursor.execute(f"SELECT content_json, revision FROM finance_payroll_settings WHERE id=1 {lock}")
        row = fetchone(cursor)
        if row is None:
            raise FinanceError("PAYROLL_SETTINGS_MISSING", "工资科目设置缺失，请联系管理员检查迁移 107。")
        return {**_loads(row["content_json"]), "revision": int(row["revision"])}

    @staticmethod
    def _social_items(cursor: Any) -> list[dict[str, Any]]:
        cursor.execute("SELECT code, name, is_fund, has_personal, base, company_rate, personal_rate, is_active, sort_order, revision"
                       " FROM finance_social_items ORDER BY sort_order, code")
        rows = fetchall(cursor)
        for row in rows:
            row["is_fund"], row["has_personal"], row["is_active"] = bool(row["is_fund"]), bool(row["has_personal"]), bool(row["is_active"])
            for field in ("base", "company_rate", "personal_rate"):
                row[field] = None if row[field] is None else Decimal(row[field])
        return rows

    @staticmethod
    def _payroll_items(cursor: Any) -> list[dict[str, Any]]:
        cursor.execute("SELECT i.id, i.name, i.kind, i.account_code, a.name AS account_name, i.sort_order, i.is_active, i.revision"
                       " FROM finance_payroll_items i LEFT JOIN finance_accounts a ON a.code=i.account_code ORDER BY i.sort_order, i.id")
        rows = fetchall(cursor)
        for row in rows:
            row["id"], row["is_active"] = int(row["id"]), bool(row["is_active"])
        return rows

    def _leaf_account(self, cursor: Any, code: str, label: str, *, roots: tuple[str, ...] | None = None) -> None:
        cursor.execute("SELECT code, root_type, is_group, is_active FROM finance_accounts WHERE code=%s", (code,))
        row = fetchone(cursor)
        if row is None or row["is_group"] or not row["is_active"]:
            raise FinanceValidationError(f"{label} {code} 不存在、已停用或不是末级科目。", code="PAYROLL_ACCOUNT_INVALID")
        if roots and row["root_type"] not in roots:
            raise FinanceValidationError(f"{label} {code} 应为费用或成本类科目。", code="PAYROLL_ACCOUNT_INVALID")

    # ---------- setup view ----------
    def payroll_setup(self) -> dict[str, Any]:
        def work(cursor: Any) -> dict[str, Any]:
            settings = self._payroll_settings(cursor)
            cursor.execute("SELECT d.id, d.code, d.name, d.wage_account, w.name AS wage_name, d.social_account, s.name AS social_name,"
                           " d.site_code, d.sort_order, d.is_active, d.revision,"
                           " (SELECT COUNT(*) FROM finance_employees e WHERE e.department_id=d.id) AS used"
                           " FROM finance_departments d JOIN finance_accounts w ON w.code=d.wage_account"
                           " JOIN finance_accounts s ON s.code=d.social_account ORDER BY d.sort_order, d.code")
            departments = [{**r, "id": int(r["id"]), "is_active": bool(r["is_active"]), "used": int(r["used"]), "revision": int(r["revision"]),
                            "sort_order": int(r["sort_order"])} for r in fetchall(cursor)]
            used_items: set[int] = set()
            cursor.execute("SELECT items_json FROM finance_payroll_lines")
            for row in fetchall(cursor):
                used_items.update(int(k) for k in (_loads(row["items_json"]) or {}))
            items = [{**i, "kind_text": ITEM_KINDS[i["kind"]], "used": i["id"] in used_items, "revision": int(i["revision"])}
                     for i in self._payroll_items(cursor)]
            social = [{"code": s["code"], "name": s["name"], "is_fund": s["is_fund"], "has_personal": s["has_personal"],
                       "base": None if s["base"] is None else text(s["base"]),
                       "company_rate": None if s["company_rate"] is None else format(s["company_rate"].normalize(), "f"),
                       "personal_rate": None if s["personal_rate"] is None else format(s["personal_rate"].normalize(), "f"),
                       "is_active": s["is_active"], "revision": int(s["revision"])} for s in self._social_items(cursor)]
            codes = [settings[f] for f in SETTINGS_FIELDS]
            cursor.execute(f"SELECT code, name FROM finance_accounts WHERE code IN ({', '.join(['%s'] * len(codes))})", tuple(codes))
            names = {r["code"]: r["name"] for r in fetchall(cursor)}
            return {"settings": {**{f: settings[f] for f in SETTINGS_FIELDS}, "names": {c: names.get(c, "") for c in codes},
                                 "revision": settings["revision"]},
                    "departments": departments, "items": items, "social_items": social}

        return self._read(work)

    def save_payroll_settings(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "工资科目只有超级管理员可以修改。", http_status=403)
        if not isinstance(payload, dict) or set(payload) - {*SETTINGS_FIELDS, "expected_revision"}:
            raise FinanceValidationError("工资科目设置内容无效。")
        revision = expected_revision(payload.get("expected_revision"))
        content = {field: parse_account_code(payload.get(field)) for field in SETTINGS_FIELDS}

        def work(cursor: Any) -> dict[str, Any]:
            current = self._payroll_settings(cursor, lock="FOR UPDATE")
            if current["revision"] != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "工资科目已被他人修改，请刷新后重试。")
            for field, label in SETTINGS_FIELDS.items():
                self._leaf_account(cursor, content[field], label)
            cursor.execute("UPDATE finance_payroll_settings SET content_json=%s, updated_by=%s, revision=revision+1 WHERE id=1",
                           (json_text(content), actor.label))
            return {"saved": True}

        return self._write(request_id=request_id, action="payroll_settings.save", target_type="payroll_settings", target_id=1,
                           payload={**content, "expected_revision": revision}, actor=actor, work=work)

    # ---------- departments ----------
    def save_department(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "部门只有超级管理员可以修改。", http_status=403)
        if not isinstance(payload, dict) or set(payload) - _DEPARTMENT_FIELDS:
            raise FinanceValidationError("部门内容无效。")
        department_id = payload.get("id")
        if department_id is not None:
            _id(department_id, "部门编号")
        revision = expected_revision(payload.get("expected_revision")) if department_id else None
        code = _text(payload.get("code"), "部门编码", 16, required=True)
        if not code.isalnum():
            raise FinanceValidationError("部门编码只能用字母和数字。")
        name = _text(payload.get("name"), "部门名称", 32, required=True)
        wage = parse_account_code(payload.get("wage_account"))
        social = parse_account_code(payload.get("social_account") or wage)
        site = _text(payload.get("site_code"), "网点", 64) or None
        sort_order, is_active = _sort_active(payload)

        def work(cursor: Any) -> dict[str, Any]:
            self._leaf_account(cursor, wage, "工资费用科目", roots=("profit_loss", "cost"))
            self._leaf_account(cursor, social, "社保费用科目", roots=("profit_loss", "cost"))
            cursor.execute("SELECT code FROM finance_departments WHERE (code=%s OR name=%s) AND id<>%s", (code, name, department_id or 0))
            for row in fetchall(cursor):
                raise FinanceValidationError(f"部门编码 {code} 已被使用。" if row["code"] == code else "已有同名部门。", code="DEPARTMENT_TAKEN")
            values = (code, name, wage, social, site, sort_order, int(is_active), actor.label)
            if department_id is None:
                cursor.execute("SELECT COUNT(*) AS n FROM finance_departments")
                if int(fetchone(cursor)["n"]) >= MAX_DEPARTMENTS:
                    raise FinanceError("DEPARTMENT_LIMIT", f"部门最多 {MAX_DEPARTMENTS} 个。")
                cursor.execute("INSERT INTO finance_departments (code, name, wage_account, social_account, site_code, sort_order, is_active,"
                               " updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", values)
                return {"id": int(cursor.lastrowid)}
            cursor.execute("SELECT revision FROM finance_departments WHERE id=%s FOR UPDATE", (department_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("部门不存在。", code="DEPARTMENT_NOT_FOUND")
            if int(row["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "部门已被他人修改，请刷新后重试。")
            cursor.execute("UPDATE finance_departments SET code=%s, name=%s, wage_account=%s, social_account=%s, site_code=%s, sort_order=%s,"
                           " is_active=%s, updated_by=%s, revision=revision+1 WHERE id=%s", (*values, department_id))
            return {"id": department_id}

        return self._write(request_id=request_id, action="department.save", target_type="department", target_id=department_id or "new",
                           payload=payload, actor=actor, work=work)

    def delete_department(self, department_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "部门只有超级管理员可以删除。", http_status=403)
        department_id = int(department_id)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT revision FROM finance_departments WHERE id=%s FOR UPDATE", (department_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("部门不存在。", code="DEPARTMENT_NOT_FOUND")
            if int(row["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "部门已被他人修改，请刷新后重试。")
            cursor.execute("SELECT (SELECT COUNT(*) FROM finance_employees WHERE department_id=%s)"
                           " + (SELECT COUNT(*) FROM finance_payroll_lines WHERE department_id=%s) AS n", (department_id, department_id))
            if int(fetchone(cursor)["n"]):
                raise FinanceError("DEPARTMENT_USED", "已有员工或工资表用这个部门，不能删除，不用时可以停用。")
            cursor.execute("DELETE FROM finance_departments WHERE id=%s", (department_id,))
            return {"id": department_id, "deleted": True}

        return self._write(request_id=request_id, action="department.delete", target_type="department", target_id=department_id,
                           payload={"expected_revision": revision}, actor=actor, work=work)

    # ---------- pay items ----------
    def save_payroll_item(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "工资项目只有超级管理员可以修改。", http_status=403)
        if not isinstance(payload, dict) or set(payload) - _ITEM_FIELDS:
            raise FinanceValidationError("工资项目内容无效。")
        item_id = payload.get("id")
        if item_id is not None:
            _id(item_id, "工资项目编号")
        revision = expected_revision(payload.get("expected_revision")) if item_id else None
        name = _text(payload.get("name"), "项目名称", 32, required=True)
        kind = payload.get("kind")
        if kind not in ITEM_KINDS:
            raise FinanceValidationError("项目类别只能是税前加项、税前减项或税后减项。")
        account = parse_account_code(payload.get("account_code")) if kind == "after_tax" else None
        sort_order, is_active = _sort_active(payload)

        def work(cursor: Any) -> dict[str, Any]:
            if account:
                self._leaf_account(cursor, account, "税后减项的贷方科目")
            cursor.execute("SELECT id FROM finance_payroll_items WHERE name=%s AND id<>%s", (name, item_id or 0))
            if fetchone(cursor):
                raise FinanceValidationError("已有同名工资项目。", code="PAYROLL_ITEM_TAKEN")
            if item_id is None:
                cursor.execute("SELECT COUNT(*) AS n FROM finance_payroll_items")
                if int(fetchone(cursor)["n"]) >= MAX_ITEMS:
                    raise FinanceError("PAYROLL_ITEM_LIMIT", f"工资项目最多 {MAX_ITEMS} 个。")
                cursor.execute("INSERT INTO finance_payroll_items (name, kind, account_code, sort_order, is_active, updated_by)"
                               " VALUES (%s, %s, %s, %s, %s, %s)", (name, kind, account, sort_order, int(is_active), actor.label))
                return {"id": int(cursor.lastrowid)}
            cursor.execute("SELECT kind, revision FROM finance_payroll_items WHERE id=%s FOR UPDATE", (item_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("工资项目不存在。", code="PAYROLL_ITEM_NOT_FOUND")
            if int(row["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "工资项目已被他人修改，请刷新后重试。")
            if row["kind"] != kind and self._item_used(cursor, item_id):
                raise FinanceError("PAYROLL_ITEM_USED", "已进过工资表的项目不能改类别，可以停用后新建。")
            cursor.execute("UPDATE finance_payroll_items SET name=%s, kind=%s, account_code=%s, sort_order=%s, is_active=%s, updated_by=%s,"
                           " revision=revision+1 WHERE id=%s", (name, kind, account, sort_order, int(is_active), actor.label, item_id))
            return {"id": item_id}

        return self._write(request_id=request_id, action="payroll_item.save", target_type="payroll_item", target_id=item_id or "new",
                           payload=payload, actor=actor, work=work)

    @staticmethod
    def _item_used(cursor: Any, item_id: int) -> bool:
        cursor.execute("SELECT COUNT(*) AS n FROM finance_payroll_lines WHERE JSON_CONTAINS_PATH(items_json, 'one', %s)", (f'$."{item_id}"',))
        return bool(int(fetchone(cursor)["n"]))

    def delete_payroll_item(self, item_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "工资项目只有超级管理员可以删除。", http_status=403)
        item_id = int(item_id)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT revision FROM finance_payroll_items WHERE id=%s FOR UPDATE", (item_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("工资项目不存在。", code="PAYROLL_ITEM_NOT_FOUND")
            if int(row["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "工资项目已被他人修改，请刷新后重试。")
            if self._item_used(cursor, item_id):
                raise FinanceError("PAYROLL_ITEM_USED", "已进过工资表的项目不能删除，不用时可以停用。")
            cursor.execute("DELETE FROM finance_payroll_items WHERE id=%s", (item_id,))
            return {"id": item_id, "deleted": True}

        return self._write(request_id=request_id, action="payroll_item.delete", target_type="payroll_item", target_id=item_id,
                           payload={"expected_revision": revision}, actor=actor, work=work)

    # ---------- social insurance ----------
    def save_social_items(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """All seven items at once: ``{items: [{code, base, company_rate, personal_rate, is_active, expected_revision}]}``."""

        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "社保公积金只有超级管理员可以修改。", http_status=403)
        rows = payload.get("items") if isinstance(payload, dict) and set(payload) == {"items"} else None
        if not isinstance(rows, list) or not rows:
            raise FinanceValidationError("社保公积金内容无效。")
        parsed = []
        for row in rows:
            if not isinstance(row, dict) or set(row) - {"code", "base", "company_rate", "personal_rate", "is_active", "expected_revision"}:
                raise FinanceValidationError("社保公积金内容无效。")
            if not isinstance(row.get("is_active", True), bool) or not isinstance(row.get("code"), str):
                raise FinanceValidationError("社保公积金内容无效。")
            parsed.append({"code": row["code"], "base": _optional_money(row.get("base"), "缴费基数"),
                           "company_rate": _rate(row.get("company_rate"), "公司比例"),
                           "personal_rate": _rate(row.get("personal_rate"), "个人比例"),
                           "is_active": row.get("is_active", True), "revision": expected_revision(row.get("expected_revision"))})

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT code, name, has_personal, revision FROM finance_social_items FOR UPDATE")
            current = {r["code"]: r for r in fetchall(cursor)}
            for row in parsed:
                item = current.get(row["code"])
                if item is None:
                    raise FinanceValidationError("社保公积金项目不存在。")
                if int(item["revision"]) != row["revision"]:
                    raise FinanceError("FINANCE_REVISION_CONFLICT", "社保公积金已被他人修改，请刷新后重试。")
                if not item["has_personal"] and row["personal_rate"] is not None:
                    raise FinanceValidationError(f"{item['name']}没有个人部分。")
                cursor.execute("UPDATE finance_social_items SET base=%s, company_rate=%s, personal_rate=%s, is_active=%s, updated_by=%s,"
                               " revision=revision+1 WHERE code=%s",
                               (None if row["base"] is None else format(row["base"], "f"),
                                None if row["company_rate"] is None else format(row["company_rate"], "f"),
                                None if row["personal_rate"] is None else format(row["personal_rate"], "f"),
                                int(row["is_active"]), actor.label, row["code"]))
            return {"saved": len(parsed)}

        return self._write(request_id=request_id, action="social_items.save", target_type="social_items", target_id="all",
                           payload=payload, actor=actor, work=work)

    # ---------- employees ----------
    @staticmethod
    def _employee_rows(cursor: Any, employee_id: int | None = None, *, lock: str = "") -> list[dict[str, Any]]:
        where, params = ("WHERE e.id=%s", (employee_id,)) if employee_id is not None else ("", ())
        cursor.execute("SELECT e.id, e.code, e.name, e.department_id, d.name AS department_name, e.join_month, e.leave_month, e.social_enabled,"
                       " e.social_base, e.fund_base, e.special_deduction, e.opening_json, e.note, e.revision, e.updated_by"
                       f" FROM finance_employees e JOIN finance_departments d ON d.id=e.department_id {where} ORDER BY e.code {lock}", params)
        rows = fetchall(cursor)
        for row in rows:
            row["id"], row["department_id"], row["revision"] = int(row["id"]), int(row["department_id"]), int(row["revision"])
            row["social_enabled"] = bool(row["social_enabled"])
            row["social_base"] = None if row["social_base"] is None else Decimal(row["social_base"])
            row["fund_base"] = None if row["fund_base"] is None else Decimal(row["fund_base"])
            row["special_deduction"] = Decimal(row["special_deduction"])
            row["opening"] = _loads(row.pop("opening_json"))
        return rows

    @staticmethod
    def _employee_view(row: dict[str, Any], used: bool) -> dict[str, Any]:
        return {**row, "social_base": None if row["social_base"] is None else text(row["social_base"]),
                "fund_base": None if row["fund_base"] is None else text(row["fund_base"]),
                "special_deduction": text(row["special_deduction"]), "used": used}

    def list_employees(self) -> list[dict[str, Any]]:
        def work(cursor: Any) -> list[dict[str, Any]]:
            cursor.execute("SELECT DISTINCT employee_id FROM finance_payroll_lines")
            used = {int(r["employee_id"]) for r in fetchall(cursor)}
            return [self._employee_view(row, row["id"] in used) for row in self._employee_rows(cursor)]

        return self._read(work)

    def save_employee(self, employee_id: int | None, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) - _EMPLOYEE_FIELDS:
            raise FinanceValidationError("员工内容无效。")
        revision = expected_revision(payload.get("expected_revision")) if employee_id else None
        code = _text(payload.get("code"), "工号", 16)
        if code and not code.isalnum():
            raise FinanceValidationError("工号只能用字母和数字。")
        social_enabled = payload.get("social_enabled", True)
        if not isinstance(social_enabled, bool):
            raise FinanceValidationError("“缴纳社保公积金”无效。")
        join_month = parse_month(payload.get("join_month"), "入职月份")
        leave_month = parse_month(payload["leave_month"], "离职月份") if payload.get("leave_month") else None
        if leave_month and leave_month < join_month:
            raise FinanceValidationError("离职月份不能早于入职月份。")
        employee = {"name": _text(payload.get("name"), "姓名", 32, required=True), "department_id": _id(payload.get("department_id"), "部门"),
                    "join_month": join_month, "leave_month": leave_month, "social_enabled": social_enabled,
                    "social_base": _optional_money(payload.get("social_base"), "社保基数"),
                    "fund_base": _optional_money(payload.get("fund_base"), "公积金基数"),
                    "special_deduction": _money(payload.get("special_deduction"), "每月专项附加扣除"),
                    "opening": parse_opening(payload.get("opening")), "note": _text(payload.get("note"), "备注", 255)}

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT is_active FROM finance_departments WHERE id=%s FOR SHARE", (employee["department_id"],))
            department = fetchone(cursor)
            if department is None or not department["is_active"]:
                raise FinanceValidationError("部门不存在或已停用。", code="DEPARTMENT_NOT_FOUND")
            new_code = code
            if employee_id is None:
                cursor.execute("SELECT COUNT(*) AS n FROM finance_employees")
                if int(fetchone(cursor)["n"]) >= MAX_EMPLOYEES:
                    raise FinanceError("EMPLOYEE_LIMIT", f"员工最多 {MAX_EMPLOYEES} 人。")
                if not new_code:
                    cursor.execute("SELECT code FROM finance_employees FOR UPDATE")
                    numbers = [int(r["code"]) for r in fetchall(cursor) if r["code"].isdigit()]
                    new_code = f"{(max(numbers) + 1) if numbers else 1:06d}"
            else:
                rows = self._employee_rows(cursor, employee_id, lock="FOR UPDATE")
                if not rows:
                    raise FinanceNotFoundError("员工不存在。", code="EMPLOYEE_NOT_FOUND")
                if rows[0]["revision"] != revision:
                    raise FinanceError("FINANCE_REVISION_CONFLICT", "员工资料已被他人修改，请刷新后重试。")
                new_code = new_code or rows[0]["code"]
            cursor.execute("SELECT id FROM finance_employees WHERE code=%s AND id<>%s", (new_code, employee_id or 0))
            if fetchone(cursor):
                raise FinanceValidationError(f"工号 {new_code} 已被使用。", code="EMPLOYEE_CODE_TAKEN")
            values = (new_code, employee["name"], employee["department_id"], employee["join_month"], employee["leave_month"],
                      int(employee["social_enabled"]), None if employee["social_base"] is None else format(employee["social_base"], "f"),
                      None if employee["fund_base"] is None else format(employee["fund_base"], "f"), format(employee["special_deduction"], "f"),
                      None if employee["opening"] is None else json_text(employee["opening"]), employee["note"], actor.label)
            if employee_id is None:
                cursor.execute("INSERT INTO finance_employees (code, name, department_id, join_month, leave_month, social_enabled, social_base,"
                               " fund_base, special_deduction, opening_json, note, updated_by, created_by)"
                               " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", (*values, actor.label))
                return {"id": int(cursor.lastrowid), "code": new_code}
            cursor.execute("UPDATE finance_employees SET code=%s, name=%s, department_id=%s, join_month=%s, leave_month=%s, social_enabled=%s,"
                           " social_base=%s, fund_base=%s, special_deduction=%s, opening_json=%s, note=%s, updated_by=%s, revision=revision+1"
                           " WHERE id=%s", (*values, employee_id))
            return {"id": employee_id, "code": new_code}

        comparable = {**payload, "opening": employee["opening"]}
        return self._write(request_id=request_id, action="employee.save", target_type="employee", target_id=employee_id or "new",
                           payload=comparable, actor=actor, work=work)

    def delete_employee(self, employee_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        employee_id = int(employee_id)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            rows = self._employee_rows(cursor, employee_id, lock="FOR UPDATE")
            if not rows:
                raise FinanceNotFoundError("员工不存在。", code="EMPLOYEE_NOT_FOUND")
            if rows[0]["revision"] != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "员工资料已被他人修改，请刷新后重试。")
            cursor.execute("SELECT COUNT(*) AS n FROM finance_payroll_lines WHERE employee_id=%s", (employee_id,))
            if int(fetchone(cursor)["n"]):
                raise FinanceError("EMPLOYEE_USED", "进过工资表的员工不能删除，离职请填离职月份。")
            cursor.execute("DELETE FROM finance_employees WHERE id=%s", (employee_id,))
            return {"id": employee_id, "deleted": True}

        return self._write(request_id=request_id, action="employee.delete", target_type="employee", target_id=employee_id,
                           payload={"expected_revision": revision}, actor=actor, work=work)
