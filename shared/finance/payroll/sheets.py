"""工资表、计提与发放（财务第⑤期，2026-12-10 用户定：当月计提、次月发放）.

- 每月一张工资表，只能新建在最近一张之后的月份（个税累计预扣要按月往后算）；新建时带出当月在职员工，
  可“复制上期”各项目金额。只有最近一张、未计提、未发放的工资表可以修改或删除。
- 保存整张表：服务端按员工资料、工资项目和社保公积金重算每行；个税最终值不填就用参考值，填了标“已按申报数修改”。
- 计提：期末结转系统模板 S07（kind='payroll_accrual'）按部门汇总：借部门工资科目（应发）、借部门社保科目（公司社保公积金），
  贷应付工资、应付社会保险费、应付住房公积金；生成的计提凭证各科目金额要与工资表一致。有有效计提凭证即“已计提”，工资表锁定。
- 发放：在工资表上选资金账户和日期（不早于工资月份）生成凭证（voucher_type='payroll'）：借应付工资（应发合计），
  贷资金账户（实发）、代扣个人社保公积金、应交个人所得税、各税后减项科目。未审核时可删除发放凭证撤回；
  发放凭证只能在工资页删除，凭证页不能改、删、作废。
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any

from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.models import (
    FinanceActor,
    expected_revision,
    month_bounds,
    month_of,
    parse_account_code,
    parse_amount,
    parse_date,
    parse_month,
    parse_request_id,
)
from shared.finance.payroll.calc import CENT, ZERO, compute_line, text

PAYROLL_REF = "payroll"
ACCRUAL_KIND = "payroll_accrual"
_LINE_FIELDS = {"employee_id", "items", "special_deduction", "tax_final"}
Key = tuple[str, str | None, str | None, int | None]


def _loads(raw: Any) -> Any:
    return json.loads(raw) if isinstance(raw, (str, bytes)) else raw


def _money(raw: Any, label: str) -> Decimal:
    value = parse_amount(raw, label)
    if value != value.quantize(CENT):
        raise FinanceValidationError(f"{label}最多两位小数。")
    return value


def _active_in(employee: dict[str, Any], month: str) -> bool:
    return employee["join_month"] <= month and (employee["leave_month"] is None or employee["leave_month"] >= month)


class PayrollMixin:
    # ---------- loaders ----------
    @staticmethod
    def _payroll_row(cursor: Any, month: str, *, lock: str = "") -> dict[str, Any] | None:
        cursor.execute(f"SELECT id, period_month, payment_voucher_id, revision, updated_by FROM finance_payrolls WHERE period_month=%s {lock}",
                       (month,))
        return fetchone(cursor)

    def _require_payroll(self, cursor: Any, month: str, *, lock: str = "") -> dict[str, Any]:
        row = self._payroll_row(cursor, month, lock=lock)
        if row is None:
            raise FinanceNotFoundError(f"{month} 还没有工资表。", code="PAYROLL_NOT_FOUND")
        return row

    @staticmethod
    def _accrual_template_id(cursor: Any) -> int | None:
        cursor.execute("SELECT id FROM finance_transfer_templates WHERE kind=%s ORDER BY id LIMIT 1", (ACCRUAL_KIND,))
        row = fetchone(cursor)
        return int(row["id"]) if row else None

    def _payroll_state(self, cursor: Any, payroll: dict[str, Any]) -> dict[str, Any]:
        template_id = self._accrual_template_id(cursor)
        accruals = self._own_vouchers(cursor, template_id, payroll["period_month"]) if template_id else []
        payment = None
        if payroll["payment_voucher_id"]:
            cursor.execute("SELECT id, voucher_no, status, reviewed_at, posting_date, total_debit FROM finance_vouchers WHERE id=%s",
                           (payroll["payment_voucher_id"],))
            row = fetchone(cursor)
            if row and row["status"] == "submitted":
                payment = {"id": int(row["id"]), "voucher_no": row["voucher_no"], "reviewed": bool(row["reviewed_at"]),
                           "posting_date": row["posting_date"].isoformat(), "amount": text(Decimal(row["total_debit"]))}
        cursor.execute("SELECT MAX(period_month) AS m FROM finance_payrolls")
        latest = fetchone(cursor)["m"]
        accrued = bool(accruals)
        return {"accrued": accrued, "accrual_vouchers": [{"id": int(v["id"]), "voucher_no": v["voucher_no"], "reviewed": bool(v["reviewed_at"])}
                                                         for v in accruals],
                "paid": payment is not None, "payment": payment, "latest": latest == payroll["period_month"],
                "editable": latest == payroll["period_month"] and not accrued and payment is None}

    @staticmethod
    def _prior_tax(cursor: Any, month: str, employees: dict[int, dict[str, Any]]) -> dict[int, dict[str, Decimal]]:
        """本年以前月份（含启用前累计）的累计数，供累计预扣法使用."""

        year = month[:4]
        result = {eid: {"income": ZERO, "months": ZERO, "social": ZERO, "special": ZERO, "tax": ZERO} for eid in employees}
        if employees:
            ids = sorted(employees)
            cursor.execute("SELECT l.employee_id, COUNT(*) AS months, SUM(l.gross) AS income, SUM(l.personal_total) AS social,"
                           " SUM(l.special_deduction) AS special, SUM(l.tax_final) AS tax FROM finance_payroll_lines l"
                           " JOIN finance_payrolls p ON p.id=l.payroll_id WHERE p.period_month>=%s AND p.period_month<%s"
                           f" AND l.employee_id IN ({', '.join(['%s'] * len(ids))}) GROUP BY l.employee_id", (f"{year}-01", month, *ids))
            for row in fetchall(cursor):
                result[int(row["employee_id"])] = {"income": Decimal(row["income"]), "months": Decimal(row["months"]),
                                                   "social": Decimal(row["social"]), "special": Decimal(row["special"]),
                                                   "tax": Decimal(row["tax"])}
        for eid, employee in employees.items():
            opening = employee["opening"]
            if opening and str(opening["year"]) == year:
                prior = result[eid]
                prior["months"] += Decimal(opening["months"])
                for field in ("income", "social", "special", "tax"):
                    prior[field] += Decimal(opening[field])
        return result

    # ---------- view ----------
    def get_payroll(self, month: Any) -> dict[str, Any]:
        month = parse_month(month)

        def work(cursor: Any) -> dict[str, Any]:
            items = self._payroll_items(cursor)
            social = self._social_items(cursor)
            employees = {e["id"]: e for e in self._employee_rows(cursor)}
            cursor.execute("SELECT MAX(period_month) AS m FROM finance_payrolls")
            latest = fetchone(cursor)["m"]
            base = {"month": month, "latest_month": latest,
                    "items": [{"id": i["id"], "name": i["name"], "kind": i["kind"], "is_active": i["is_active"]} for i in items],
                    "social_items": [{"code": s["code"], "name": s["name"], "is_fund": s["is_fund"], "has_personal": s["has_personal"]}
                                     for s in social]}
            payroll = self._payroll_row(cursor, month)
            if payroll is None:
                return {**base, "exists": False, "can_create": latest is None or month > latest,
                        "candidates": [e["id"] for e in employees.values() if _active_in(e, month)]}
            cursor.execute("SELECT l.*, d.name AS department_name FROM finance_payroll_lines l JOIN finance_departments d ON d.id=l.department_id"
                           " WHERE l.payroll_id=%s", (payroll["id"],))
            lines = []
            totals: dict[str, Decimal] = {}
            for row in fetchall(cursor):
                employee = employees.get(int(row["employee_id"]))
                amounts = {k: text(Decimal(v)) for k, v in (_loads(row["items_json"]) or {}).items()}
                personal = {k: text(Decimal(v)) for k, v in (_loads(row["social_personal_json"]) or {}).items()}
                company = {k: text(Decimal(v)) for k, v in (_loads(row["social_company_json"]) or {}).items()}
                line = {"employee_id": int(row["employee_id"]), "code": employee["code"] if employee else "", "name": employee["name"] if employee else "",
                        "department_id": int(row["department_id"]), "department_name": row["department_name"], "items": amounts,
                        "personal": personal, "company": company}
                for field in ("gross", "personal_total", "company_social", "company_fund", "special_deduction", "tax_reference", "tax_final",
                              "after_tax", "net"):
                    value = Decimal(row[field])
                    line[field] = text(value)
                    totals[field] = totals.get(field, ZERO) + value
                for key, value in amounts.items():
                    totals[f"item:{key}"] = totals.get(f"item:{key}", ZERO) + Decimal(value)
                for key, value in personal.items():
                    totals[f"personal:{key}"] = totals.get(f"personal:{key}", ZERO) + Decimal(value)
                for key, value in company.items():
                    totals[f"company:{key}"] = totals.get(f"company:{key}", ZERO) + Decimal(value)
                line["tax_overridden"] = bool(row["tax_overridden"])
                line["tax_detail"] = _loads(row["tax_json"])
                lines.append(line)
            lines.sort(key=lambda x: x["code"])
            in_sheet = {line["employee_id"] for line in lines}
            return {**base, "exists": True, "id": int(payroll["id"]), "revision": int(payroll["revision"]), "updated_by": payroll["updated_by"],
                    **self._payroll_state(cursor, payroll), "lines": lines, "totals": {k: text(v) for k, v in totals.items()},
                    "addable": [e["id"] for e in employees.values() if e["id"] not in in_sheet and _active_in(e, month)]}

        return self._read(work)

    # ---------- create / save / delete ----------
    def _compute_lines(self, cursor: Any, month: str, raw_lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        items = self._payroll_items(cursor)
        item_ids = {i["id"]: i for i in items}
        social = self._social_items(cursor)
        employees = {e["id"]: e for e in self._employee_rows(cursor)}
        for raw in raw_lines:
            employee = employees.get(raw["employee_id"])
            if employee is None:
                raise FinanceValidationError("工资表里有不存在的员工，请刷新后重试。", code="EMPLOYEE_NOT_FOUND")
            for item_id, amount in raw["items"].items():
                item = item_ids.get(item_id)
                if item is None or (not item["is_active"] and amount):
                    raise FinanceValidationError("工资项目不存在或已停用，请刷新后重试。", code="PAYROLL_ITEM_NOT_FOUND")
        priors = self._prior_tax(cursor, month, {r["employee_id"]: employees[r["employee_id"]] for r in raw_lines})
        out = []
        for raw in raw_lines:
            employee = employees[raw["employee_id"]]
            special = employee["special_deduction"] if raw["special_deduction"] is None else raw["special_deduction"]
            result = compute_line(items=items, amounts=raw["items"], social_items=social, employee=employee, special=special,
                                  prior=priors[raw["employee_id"]], tax_final=raw["tax_final"])
            out.append({"employee": employee, "items": raw["items"], "special": special, **result})
        return out

    @staticmethod
    def _insert_payroll_lines(cursor: Any, payroll_id: int, lines: list[dict[str, Any]]) -> None:
        cursor.execute("DELETE FROM finance_payroll_lines WHERE payroll_id=%s", (payroll_id,))
        if not lines:
            return
        cursor.executemany(
            "INSERT INTO finance_payroll_lines (payroll_id, employee_id, department_id, items_json, gross, social_personal_json,"
            " social_company_json, personal_total, company_social, company_fund, special_deduction, tax_json, tax_reference, tax_final,"
            " tax_overridden, after_tax, net) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [(payroll_id, line["employee"]["id"], line["employee"]["department_id"],
              json_text({str(k): text(v) for k, v in line["items"].items() if v}), text(line["gross"]),
              json_text({k: text(v) for k, v in line["personal"].items()}), json_text({k: text(v) for k, v in line["company"].items()}),
              text(line["personal_total"]), text(line["company_social"]), text(line["company_fund"]), text(line["special"]),
              json_text(line["tax_detail"]), text(line["tax_reference"]), text(line["tax_final"]), int(line["tax_overridden"]),
              text(line["after_tax"]), text(line["net"])) for line in lines])

    @staticmethod
    def _parse_lines(raw: Any) -> list[dict[str, Any]]:
        if not isinstance(raw, list) or len(raw) > 2000:
            raise FinanceValidationError("工资表内容无效。")
        seen: set[int] = set()
        out = []
        for row in raw:
            if not isinstance(row, dict) or set(row) - _LINE_FIELDS:
                raise FinanceValidationError("工资表内容无效。")
            employee_id = row.get("employee_id")
            if isinstance(employee_id, bool) or not isinstance(employee_id, int) or employee_id <= 0 or employee_id in seen:
                raise FinanceValidationError("工资表的员工无效或重复。")
            seen.add(employee_id)
            items = row.get("items") or {}
            if not isinstance(items, dict):
                raise FinanceValidationError("工资项目金额无效。")
            amounts: dict[int, Decimal] = {}
            for key, value in items.items():
                if not str(key).isdigit():
                    raise FinanceValidationError("工资项目无效。")
                amounts[int(key)] = _money(value, "工资项目金额")
            special = None if row.get("special_deduction") in (None, "") else _money(row["special_deduction"], "专项附加扣除")
            tax_final = None if row.get("tax_final") in (None, "") else _money(row["tax_final"], "个税")
            out.append({"employee_id": employee_id, "items": amounts, "special_deduction": special, "tax_final": tax_final})
        return out

    def create_payroll(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) - {"month", "copy_previous"}:
            raise FinanceValidationError("新建工资表的内容无效。")
        month = parse_month(payload.get("month"))
        copy_previous = payload.get("copy_previous", False)
        if not isinstance(copy_previous, bool):
            raise FinanceValidationError("“复制上期”无效。")

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT period_month FROM finance_payrolls ORDER BY period_month DESC LIMIT 1 FOR UPDATE")
            latest = fetchone(cursor)
            if latest and latest["period_month"] >= month:
                raise FinanceError("PAYROLL_NOT_LATEST", f"只能在最近一张工资表（{latest['period_month']}）之后新建。")
            employees = [e for e in self._employee_rows(cursor) if _active_in(e, month)]
            previous: dict[int, dict[int, Decimal]] = {}
            if copy_previous and latest:
                active_items = {i["id"] for i in self._payroll_items(cursor) if i["is_active"]}
                cursor.execute("SELECT l.employee_id, l.items_json FROM finance_payroll_lines l JOIN finance_payrolls p ON p.id=l.payroll_id"
                               " WHERE p.period_month=%s", (latest["period_month"],))
                for row in fetchall(cursor):
                    previous[int(row["employee_id"])] = {int(k): Decimal(v) for k, v in (_loads(row["items_json"]) or {}).items()
                                                         if int(k) in active_items}
            raw = [{"employee_id": e["id"], "items": previous.get(e["id"], {}), "special_deduction": None, "tax_final": None} for e in employees]
            cursor.execute("INSERT INTO finance_payrolls (period_month, created_by, updated_by) VALUES (%s, %s, %s)", (month, actor.label, actor.label))
            payroll_id = int(cursor.lastrowid)
            self._insert_payroll_lines(cursor, payroll_id, self._compute_lines(cursor, month, raw))
            return {"id": payroll_id, "month": month, "employees": len(raw)}

        return self._write(request_id=request_id, action="payroll.create", target_type="payroll", target_id=month, payload=payload,
                           actor=actor, work=work)

    def save_payroll(self, month: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        month = parse_month(month)
        if not isinstance(payload, dict) or set(payload) - {"lines", "expected_revision"}:
            raise FinanceValidationError("工资表内容无效。")
        revision = expected_revision(payload.get("expected_revision"))
        raw = self._parse_lines(payload.get("lines"))

        def work(cursor: Any) -> dict[str, Any]:
            payroll = self._require_payroll(cursor, month, lock="FOR UPDATE")
            if int(payroll["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "工资表已被他人修改，请刷新后重试。")
            state = self._payroll_state(cursor, payroll)
            if not state["editable"]:
                raise FinanceError("PAYROLL_LOCKED", self._locked_reason(state))
            self._insert_payroll_lines(cursor, int(payroll["id"]), self._compute_lines(cursor, month, raw))
            cursor.execute("UPDATE finance_payrolls SET updated_by=%s, revision=revision+1 WHERE id=%s", (actor.label, payroll["id"]))
            return {"month": month, "employees": len(raw)}

        comparable = {"expected_revision": revision, "lines": [{**r, "items": {str(k): format(v, "f") for k, v in r["items"].items()},
                                                                "special_deduction": None if r["special_deduction"] is None else format(r["special_deduction"], "f"),
                                                                "tax_final": None if r["tax_final"] is None else format(r["tax_final"], "f")}
                                                               for r in raw]}
        return self._write(request_id=request_id, action="payroll.save", target_type="payroll", target_id=month, payload=comparable,
                           actor=actor, work=work)

    @staticmethod
    def _locked_reason(state: dict[str, Any]) -> str:
        if state["paid"]:
            return "工资已发放，要修改请先删除发放凭证。"
        if state["accrued"]:
            return "工资已计提，要修改请先删除计提凭证（期末结转生成的“计提工资”凭证）。"
        return "只有最近一张工资表可以修改。"

    def delete_payroll(self, month: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        month = parse_month(month)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            payroll = self._require_payroll(cursor, month, lock="FOR UPDATE")
            if int(payroll["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "工资表已被他人修改，请刷新后重试。")
            state = self._payroll_state(cursor, payroll)
            if not state["editable"]:
                raise FinanceError("PAYROLL_LOCKED", self._locked_reason(state))
            cursor.execute("DELETE FROM finance_payroll_lines WHERE payroll_id=%s", (payroll["id"],))
            cursor.execute("DELETE FROM finance_payrolls WHERE id=%s", (payroll["id"],))
            return {"month": month, "deleted": True}

        return self._write(request_id=request_id, action="payroll.delete", target_type="payroll", target_id=month,
                           payload={"expected_revision": revision}, actor=actor, work=work)

    # ---------- accrual (期末结转 S07) ----------
    def _payroll_accrual_should(self, cursor: Any, month: str) -> dict[Key, Decimal]:
        """Signed lines (debit +) the month's sheet should have accrued; empty when there is no sheet."""

        payroll = self._payroll_row(cursor, month)
        if payroll is None:
            return {}
        settings = self._payroll_settings(cursor)
        cursor.execute("SELECT d.wage_account, d.social_account, d.site_code, SUM(l.gross) AS gross, SUM(l.company_social) AS social,"
                       " SUM(l.company_fund) AS fund FROM finance_payroll_lines l JOIN finance_departments d ON d.id=l.department_id"
                       " WHERE l.payroll_id=%s GROUP BY d.id, d.wage_account, d.social_account, d.site_code", (payroll["id"],))
        should: dict[Key, Decimal] = {}

        def add(key: Key, value: Decimal) -> None:
            if value:
                should[key] = should.get(key, ZERO) + value

        for row in fetchall(cursor):
            gross, social, fund = Decimal(row["gross"]), Decimal(row["social"]), Decimal(row["fund"])
            add((row["wage_account"], row["site_code"], None, None), gross)
            add((row["social_account"], row["site_code"], None, None), social + fund)
            add((settings["wage_payable"], None, None, None), -gross)
            add((settings["social_payable"], None, None, None), -social)
            add((settings["fund_payable"], None, None, None), -fund)
        return {k: v for k, v in should.items() if v}

    def _check_payroll_accrual(self, cursor: Any, month: str, voucher: dict[str, Any]) -> None:
        """计提工资凭证各科目的金额要与工资表一致（按科目核对）."""

        payroll = self._payroll_row(cursor, month, lock="FOR SHARE")
        if payroll is None:
            raise FinanceError("PAYROLL_NOT_FOUND", f"{month} 还没有工资表。")
        expected: dict[str, Decimal] = {}
        for (code, _site, _line, _party), value in self._payroll_accrual_should(cursor, month).items():
            expected[code] = expected.get(code, ZERO) + value
        actual: dict[str, Decimal] = {}
        for line in voucher["lines"]:
            actual[line["account_code"]] = actual.get(line["account_code"], ZERO) + line["debit"] - line["credit"]
        if {k: v for k, v in actual.items() if v} != {k: v for k, v in expected.items() if v}:
            raise FinanceError("PAYROLL_ACCRUAL_MISMATCH", "计提工资凭证各科目的金额要与工资表一致；要改金额请先改工资表，再重新测算。")

    def _refuse_if_payroll_paid(self, cursor: Any, voucher: dict[str, Any]) -> None:
        """已发放的月份不能删计提工资凭证（先删发放凭证）."""

        template_id, _, month = str(voucher["ref_id"] or "").partition(":")
        if not template_id.isdigit() or int(template_id) != self._accrual_template_id(cursor):
            return
        payroll = self._payroll_row(cursor, month, lock="FOR SHARE")
        if payroll and self._payroll_state(cursor, payroll)["paid"]:
            raise FinanceError("PAYROLL_PAID", f"{month} 工资已发放，要删计提凭证请先在“工资”页删除发放凭证。")

    # ---------- payment ----------
    def pay_payroll(self, month: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        month = parse_month(month)
        if not isinstance(payload, dict) or set(payload) - {"fund_account", "posting_date", "summary", "expected_revision"}:
            raise FinanceValidationError("发放工资的内容无效。")
        revision = expected_revision(payload.get("expected_revision"))
        fund_account = parse_account_code(payload.get("fund_account"))
        posting_date = parse_date(payload.get("posting_date"), "发放日期")
        summary = (str(payload.get("summary") or "").strip() or f"发放{month}工资")[:255]
        if month_of(posting_date) < month:
            raise FinanceValidationError("发放日期不能早于工资月份。", code="PAYROLL_PAY_DATE")

        def work(cursor: Any) -> dict[str, Any]:
            payroll = self._require_payroll(cursor, month, lock="FOR UPDATE")
            if int(payroll["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "工资表已被他人修改，请刷新后重试。")
            state = self._payroll_state(cursor, payroll)
            if state["paid"]:
                raise FinanceError("PAYROLL_PAID", "这个月的工资已发放。")
            if not state["accrued"]:
                raise FinanceError("PAYROLL_NOT_ACCRUED", "请先在“期末结转”生成本月“计提工资”凭证，再发放。")
            fund = self._fund_by_code(cursor, fund_account, lock="FOR SHARE")
            if not fund["is_enabled"]:
                raise FinanceValidationError("资金账户已停用。", code="FUND_ACCOUNT_DISABLED")
            settings = self._payroll_settings(cursor)
            cursor.execute("SELECT SUM(gross) AS gross, SUM(personal_total) AS personal, SUM(tax_final) AS tax, SUM(net) AS net"
                           " FROM finance_payroll_lines WHERE payroll_id=%s", (payroll["id"],))
            totals = {k: Decimal(v or 0) for k, v in fetchone(cursor).items()}
            after_tax: dict[str, Decimal] = {}
            items = {i["id"]: i for i in self._payroll_items(cursor)}
            cursor.execute("SELECT items_json FROM finance_payroll_lines WHERE payroll_id=%s", (payroll["id"],))
            for row in fetchall(cursor):
                for key, value in (_loads(row["items_json"]) or {}).items():
                    item = items.get(int(key))
                    if item and item["kind"] == "after_tax" and Decimal(value):
                        after_tax[item["account_code"]] = after_tax.get(item["account_code"], ZERO) + Decimal(value)
            cursor.execute("SELECT e.name FROM finance_payroll_lines l JOIN finance_employees e ON e.id=l.employee_id"
                           " WHERE l.payroll_id=%s AND l.net<0 ORDER BY e.code", (payroll["id"],))
            negative = [r["name"] for r in fetchall(cursor)]
            if negative:
                raise FinanceError("PAYROLL_NET_NEGATIVE", "实发为负数，请先改工资表：" + "、".join(negative[:5]))
            if totals["gross"] <= 0:
                raise FinanceError("PAYROLL_EMPTY", "工资表应发合计为 0，没有要发放的。")
            lines: list[tuple[str, Decimal, Decimal]] = [(settings["wage_payable"], totals["gross"], ZERO)]
            for code, amount in ((fund_account, totals["net"]), (settings["withheld_account"], totals["personal"]),
                                 (settings["tax_account"], totals["tax"]), *sorted(after_tax.items())):
                if amount:
                    lines.append((code, ZERO, amount))
            rows = [{"line_no": n, "account_code": code, "debit": d, "credit": c, "party_id": None, "summary": summary, "site_code": None,
                     "source_id": None, "business_line": None, "fee_level": None, "waybill_no": None}
                    for n, (code, d, c) in enumerate(lines, start=1)]
            voucher = {"voucher_type": "payroll", "posting_date": posting_date, "period_month": month_of(posting_date), "summary": summary,
                       "attachment_count": 0, "lines": rows, "post": True}
            self._require_not_before_start(cursor, voucher)
            self._require_known_accounts(cursor, voucher)
            voucher_id = self._insert_draft(cursor, voucher, request_id_value, actor, ref_type=PAYROLL_REF, ref_id=f"payment:{payroll['id']}")
            posted = self._submit_in_tx(cursor, voucher_id, actor)
            cursor.execute("UPDATE finance_payrolls SET payment_voucher_id=%s, updated_by=%s, revision=revision+1 WHERE id=%s",
                           (voucher_id, actor.label, payroll["id"]))
            return posted

        request_id_value = parse_request_id(request_id)
        return self._write(request_id=request_id_value, action="payroll.pay", target_type="payroll", target_id=month,
                           payload={"fund_account": fund_account, "posting_date": posting_date.isoformat(), "summary": summary,
                                    "expected_revision": revision}, actor=actor, work=work)

    def delete_payroll_payment(self, month: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        month = parse_month(month)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            payroll = self._require_payroll(cursor, month, lock="FOR UPDATE")
            if int(payroll["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "工资表已被他人修改，请刷新后重试。")
            if not payroll["payment_voucher_id"]:
                raise FinanceError("PAYROLL_NOT_PAID", "这个月的工资还没有发放。")
            self._remove_payroll_voucher(cursor, int(payroll["payment_voucher_id"]), actor)
            cursor.execute("UPDATE finance_payrolls SET payment_voucher_id=NULL, updated_by=%s, revision=revision+1 WHERE id=%s",
                           (actor.label, payroll["id"]))
            return {"month": month, "deleted": True}

        return self._write(request_id=request_id, action="payroll.payment_delete", target_type="payroll", target_id=month,
                           payload={"expected_revision": revision}, actor=actor, work=work)

    def _remove_payroll_voucher(self, cursor: Any, voucher_id: int, actor: FinanceActor) -> None:
        voucher = self._voucher_row(cursor, voucher_id, lock="FOR UPDATE")
        if voucher["status"] != "submitted":
            return
        if voucher["reviewed_at"]:
            raise FinanceError("VOUCHER_REVIEWED", f"凭证 {voucher['voucher_no']} 已审核，请先取消审核。")
        cursor.execute("SELECT status FROM finance_periods WHERE period_month=%s", (voucher["period_month"],))
        period = fetchone(cursor)
        if period and period["status"] != "open":
            raise FinanceError("PERIOD_CLOSED", f"{voucher['period_month']} 已封账，不能删除发放凭证。")
        self._reverse_gl(cursor, voucher, actor, "删除")
        cursor.execute("UPDATE finance_vouchers SET status='deleted', voucher_no=NULL, deleted_by=%s, deleted_at=CURRENT_TIMESTAMP(6),"
                       " revision=revision+1 WHERE id=%s", (actor.label, voucher_id))

    # ---------- reports ----------
    def payroll_summary(self, year: Any) -> dict[str, Any]:
        """工资统计：按月份×部门的应发、个人社保公积金、公司社保公积金、个税、税后减项、实发."""

        if isinstance(year, bool) or not str(year).isdigit() or not 2000 <= int(year) <= 2100:
            raise FinanceValidationError("年份无效。")
        year = int(year)

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT p.period_month, d.name AS department, COUNT(*) AS people, SUM(l.gross) AS gross,"
                           " SUM(l.personal_total) AS personal, SUM(l.company_social + l.company_fund) AS company, SUM(l.tax_final) AS tax,"
                           " SUM(l.after_tax) AS after_tax, SUM(l.net) AS net FROM finance_payroll_lines l"
                           " JOIN finance_payrolls p ON p.id=l.payroll_id JOIN finance_departments d ON d.id=l.department_id"
                           " WHERE p.period_month BETWEEN %s AND %s GROUP BY p.period_month, d.id, d.name ORDER BY p.period_month, d.name",
                           (f"{year}-01", f"{year}-12"))
            rows = []
            total: dict[str, Decimal] = {}
            for row in fetchall(cursor):
                item = {"month": row["period_month"], "department": row["department"], "people": int(row["people"])}
                for field in ("gross", "personal", "company", "tax", "after_tax", "net"):
                    value = Decimal(row[field])
                    item[field] = text(value)
                    total[field] = total.get(field, ZERO) + value
                rows.append(item)
            return {"year": year, "rows": rows, "total": {k: text(v) for k, v in total.items()}}

        return self._read(work)

    def _payroll_close_checks(self, cursor: Any, month: str) -> list[dict[str, Any]]:
        """提醒（不拦）：上月工资已计提但还没发放."""

        start, _ = month_bounds(month)
        previous = month_of(start - dt.timedelta(days=1))
        payroll = self._payroll_row(cursor, previous)
        if payroll is None:
            return []
        state = self._payroll_state(cursor, payroll)
        if not state["accrued"]:
            return []
        return [{"key": "payroll_paid", "group": "other", "label": f"{previous} 工资已发放", "ok": state["paid"], "blocking": False,
                 "detail": "已发放" if state["paid"] else f"{previous} 工资已计提，还没在“工资”页生成发放凭证"}]
