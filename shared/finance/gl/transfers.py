"""期末结转（财务第②期，2026-12-05 用户定，照用友 T+ 的期间损益结转与自定义结转）.

Every transfer is made by a person on the 期末结转 tab: the page measures each
template for a month and the person clicks 生成凭证; the proposed voucher opens
in the voucher dialog, may be changed, and is saved as an ordinary 未审核
voucher (it needs review like any other). Closing a month no longer makes any
voucher; it only checks that the profit and loss accounts are transferred.

Re-running after the books change is not a correction (用户 2026-12-05): the
new voucher carries only the difference, 这次要转 = 本月应转 − 本月已转, and
earlier transfer vouchers stay as they are. 本月应转 is computed from the GL
without this template's own vouchers of the month; 本月已转 is the sum of those
vouchers (``ref_type='transfer_template'``, ``ref_id='{template id}:{month}'``).

Kinds:
- ``vat`` / ``surtax`` / ``income_tax`` (system, 2026-12-05): 税金计提, see
  ``tax_transfers``; they make ``transfer`` vouchers.
- ``profit_loss`` (system): every 损益 leaf balance → 本年利润; 收入、支出分别结转
  makes two vouchers. ``year_end`` (system, December): 本年利润 → 未分配利润.
  Both make ``closing`` vouchers, which the 利润表 leaves out.
- ``mapping`` (对应结转): a source account (a group means its leaves) moves its
  balance / month debit / month credit to targets by percentage; the side
  follows the source's normal balance. ``formula`` (公式结转): fixed lines of
  account, side and formula. Both make ``transfer`` vouchers, which count in
  the 利润表 like any other.
Every template has a 模版编码 and a name (both unique). The page shows the
templates first and measures only the ticked ones when 测算金额 is clicked (好会计
works the same way). Templates are kept by the super administrator; generating
needs finance write.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.gl.tax_transfers import (
    parse_tax_content,
    should_income_tax,
    should_surtax,
    should_vat,
    tax_accounts,
    tax_applicable,
)
from shared.finance.gl.transfer_formula import BALANCING, evaluate, formula_accounts, parse_formula
from shared.finance.gl.vouchers import MAX_LINES, amount_text, parse_voucher
from shared.finance.models import (
    FinanceActor,
    expected_revision,
    month_bounds,
    optional_text,
    parse_account_code,
    parse_month,
    parse_request_id,
)

ZERO = Decimal("0")
CENT = Decimal("0.01")
HUNDRED = Decimal("100")
REF_TYPE = "transfer_template"
KINDS = {"mapping": "对应结转", "formula": "公式结转", "profit_loss": "结转损益", "year_end": "年末结转",
         "vat": "计提增值税", "surtax": "计提附加税", "income_tax": "计提所得税",
         "depreciation": "计提折旧", "asset_clearing": "结转固定资产清理", "payroll_accrual": "计提工资"}
CLOSING_KINDS = ("profit_loss", "year_end")
TAX_KINDS = ("vat", "surtax", "income_tax")
# 财务第④期（2026-12-10）：计提折旧按资产卡片算；结转固定资产清理把 1606 余额转营业外收支。
ASSET_KINDS = ("depreciation", "asset_clearing")
# 财务第⑤期（2026-12-10）：计提工资按工资表按部门汇总。
PAYROLL_KINDS = ("payroll_accrual",)
BUILTIN_KINDS = CLOSING_KINDS + TAX_KINDS + ASSET_KINDS + PAYROLL_KINDS
_CLEARING_FIELDS = {"clearing_account": "清理科目", "gain_account": "净收益转入科目", "loss_account": "净损失转入科目"}
CODE_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
SOURCE_VALUES = {"balance": "期末余额", "period_debit": "本期借方发生额", "period_credit": "本期贷方发生额"}
SOURCE_FILTERS = {"none": "全部", "no_site": "只转未分网点的部分", "no_business_line": "只转未分业务线的部分"}
MAX_TEMPLATES = 100
MAX_TARGETS = 50
_TEMPLATE_FIELDS = {"id", "code", "name", "kind", "summary", "is_active", "sort_order", "content", "expected_revision"}

Key = tuple[str, str | None, str | None, int | None]  # account, site, business line, party


def _cent(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _dim(raw: Any, label: str, limit: int = 64) -> str | None:
    return optional_text(raw, label, limit) or None


def _party(raw: Any, label: str) -> int | None:
    if raw in (None, ""):
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise FinanceValidationError(f"{label}往来单位无效。")
    return raw


def _code(raw: Any) -> str:
    code = str(raw or "").strip()
    if not code:
        raise FinanceValidationError("请填写模版编码。", code="TRANSFER_CODE_REQUIRED")
    if len(code) > 32 or set(code) - CODE_CHARS:
        raise FinanceValidationError("模版编码只能用字母、数字、- 和 _，最多 32 位。", code="TRANSFER_CODE_INVALID")
    return code


def applicable(kind: str, content: dict[str, Any], month: str) -> bool:
    if kind == "year_end":
        return month.endswith("-12")
    if kind in TAX_KINDS:
        return tax_applicable(kind, content, month)
    return True


def _ratio(raw: Any, label: str) -> Decimal:
    try:
        value = Decimal(str(raw).strip())
    except Exception:
        raise FinanceValidationError(f"{label}比例无效。") from None
    if not value.is_finite() or value <= 0 or value > HUNDRED or value != value.quantize(CENT):
        raise FinanceValidationError(f"{label}比例应在 0–100 之间，最多两位小数。")
    return value


def parse_transfer_template(payload: Any, *, builtin_kind: str | None = None) -> dict[str, Any]:
    """Validate a template; a system template keeps its name and kind and only changes its options."""

    if not isinstance(payload, dict) or set(payload) - _TEMPLATE_FIELDS:
        raise FinanceValidationError("结转模板内容无效。")
    kind = builtin_kind or payload.get("kind")
    if kind not in KINDS or (builtin_kind is None and kind in BUILTIN_KINDS):
        raise FinanceValidationError("结转方式只能是对应结转或公式结转。", code="TRANSFER_KIND_INVALID")
    name = optional_text(payload.get("name"), "模板名称", 64)
    if not name and builtin_kind is None:
        raise FinanceValidationError("请填写模板名称。", code="TRANSFER_NAME_REQUIRED")
    code = _code(payload.get("code")) if builtin_kind is None else ""
    summary = optional_text(payload.get("summary"), "凭证摘要", 255) or ""
    is_active = payload.get("is_active", True)
    sort_order = payload.get("sort_order", 0)
    if not isinstance(is_active, bool) or isinstance(sort_order, bool) or not isinstance(sort_order, int) or not 0 <= sort_order <= 9999:
        raise FinanceValidationError("启用状态或排序无效。")
    content = payload.get("content") or {}
    if not isinstance(content, dict):
        raise FinanceValidationError("结转模板内容无效。")
    if kind == "profit_loss":
        if set(content) - {"separate"} or not isinstance(content.get("separate", False), bool):
            raise FinanceValidationError("结转损益选项无效。")
        content = {"separate": bool(content.get("separate", False))}
    elif kind in ("year_end", "depreciation", "payroll_accrual"):
        content = {}
    elif kind == "asset_clearing":
        if set(content) != set(_CLEARING_FIELDS):
            raise FinanceValidationError("结转固定资产清理的科目设置无效。")
        content = {field: parse_account_code(content[field]) for field in _CLEARING_FIELDS}
    elif kind in TAX_KINDS:
        content = parse_tax_content(kind, content)
    elif kind == "mapping":
        content = _parse_mapping(content)
    else:
        content = _parse_formula(content)
    return {"code": code, "name": name, "kind": kind, "summary": summary, "is_active": is_active, "sort_order": sort_order,
            "content": content}


def _parse_mapping(content: dict[str, Any]) -> dict[str, Any]:
    if set(content) - {"source", "targets"}:
        raise FinanceValidationError("对应结转内容无效。")
    source = content.get("source")
    if not isinstance(source, dict) or set(source) - {"account_code", "value", "filter"}:
        raise FinanceValidationError("请设置转出科目。")
    value = source.get("value") or "balance"
    flt = source.get("filter") or "none"
    if value not in SOURCE_VALUES or flt not in SOURCE_FILTERS:
        raise FinanceValidationError("转出取数方式无效。")
    parsed_source = {"account_code": parse_account_code(source.get("account_code")), "value": value, "filter": flt}
    targets = content.get("targets")
    if not isinstance(targets, list) or not targets:
        raise FinanceValidationError("至少需要一个转入科目。", code="TRANSFER_TARGETS_REQUIRED")
    if len(targets) > MAX_TARGETS:
        raise FinanceValidationError(f"转入科目最多 {MAX_TARGETS} 行。")
    parsed_targets, total = [], ZERO
    for index, raw in enumerate(targets, start=1):
        label = f"第 {index} 行转入"
        if not isinstance(raw, dict) or set(raw) - {"account_code", "site_code", "business_line", "party_id", "ratio"}:
            raise FinanceValidationError(f"{label}内容无效。")
        code = raw.get("account_code")
        target = {
            "account_code": parse_account_code(code) if code else "",
            "site_code": _dim(raw.get("site_code"), f"{label}网点"),
            "business_line": _dim(raw.get("business_line"), f"{label}业务线"),
            "party_id": _party(raw.get("party_id"), label),
            "ratio": _ratio(raw.get("ratio"), label),
        }
        total += target["ratio"]
        if not target["account_code"] and target["party_id"]:
            raise FinanceValidationError(f"{label}与转出科目相同时，往来单位跟随转出科目。")
        same_slot = not target["account_code"] or target["account_code"] == parsed_source["account_code"]
        if same_slot and (flt == "none" or (flt == "no_site" and not target["site_code"])
                          or (flt == "no_business_line" and not target["business_line"])):
            raise FinanceValidationError(f"{label}与转出科目相同，要选“只转未分网点/业务线的部分”并填写转入的网点/业务线。",
                                         code="TRANSFER_TARGET_SAME")
        parsed_targets.append({**target, "ratio": format(target["ratio"], "f")})
    if total != HUNDRED:
        raise FinanceValidationError(f"转入比例合计应为 100%，现为 {total.normalize():f}%。", code="TRANSFER_RATIO_TOTAL")
    return {"source": parsed_source, "targets": parsed_targets}


def _parse_formula(content: dict[str, Any]) -> dict[str, Any]:
    if set(content) - {"lines"}:
        raise FinanceValidationError("公式结转内容无效。")
    lines = content.get("lines")
    if not isinstance(lines, list) or len(lines) < 2:
        raise FinanceValidationError("公式结转至少需要两行。", code="TRANSFER_LINES_REQUIRED")
    if len(lines) > MAX_LINES:
        raise FinanceValidationError(f"公式结转最多 {MAX_LINES} 行。")
    parsed, balancing = [], 0
    for index, raw in enumerate(lines, start=1):
        label = f"第 {index} 行"
        if not isinstance(raw, dict) or set(raw) - {"summary", "account_code", "direction", "formula", "site_code",
                                                    "business_line", "party_id"}:
            raise FinanceValidationError(f"{label}内容无效。")
        if raw.get("direction") not in ("debit", "credit"):
            raise FinanceValidationError(f"{label}请选择借或贷。")
        formula = str(raw.get("formula") or "").strip()
        try:
            tree = parse_formula(formula)
        except FinanceValidationError as exc:
            raise FinanceValidationError(f"{label}{exc.message}", code=exc.code) from None
        balancing += tree == BALANCING
        parsed.append({"summary": optional_text(raw.get("summary"), f"{label}摘要", 255) or "",
                       "account_code": parse_account_code(raw.get("account_code")), "direction": raw["direction"],
                       "formula": formula, "site_code": _dim(raw.get("site_code"), f"{label}网点"),
                       "business_line": _dim(raw.get("business_line"), f"{label}业务线"),
                       "party_id": _party(raw.get("party_id"), label)})
    if balancing > 1:
        raise FinanceValidationError("“借贷差额”只能用在一行。", code="TRANSFER_FORMULA_INVALID")
    return {"lines": parsed}


def _signed_lines(lines: dict[Key, Decimal]) -> dict[Key, Decimal]:
    return {key: value for key, value in lines.items() if value != 0}


class TransfersMixin:
    # ---------- templates ----------
    @staticmethod
    def _template_rows(cursor: Any, *, lock: str = "") -> list[dict[str, Any]]:
        cursor.execute("SELECT id, code, name, kind, is_builtin, sort_order, is_active, summary, content_json, revision, updated_by,"
                       f" updated_at FROM finance_transfer_templates ORDER BY sort_order, id {lock}")
        rows = fetchall(cursor)
        for row in rows:
            content = row["content_json"]
            row["content"] = json.loads(content) if isinstance(content, (str, bytes)) else (content or {})
        return rows

    @staticmethod
    def _transfer_accounts(cursor: Any) -> dict[str, dict[str, Any]]:
        cursor.execute("SELECT code, name, root_type, normal_balance, is_group, requires_party FROM finance_accounts")
        return {row["code"]: row for row in fetchall(cursor)}

    @staticmethod
    def _template_view(row: dict[str, Any]) -> dict[str, Any]:
        return {"id": int(row["id"]), "code": row["code"], "name": row["name"], "kind": row["kind"], "kind_text": KINDS[row["kind"]],
                "is_builtin": bool(row["is_builtin"]), "sort_order": int(row["sort_order"]), "is_active": bool(row["is_active"]),
                "summary": row["summary"], "content": row["content"], "revision": int(row["revision"]),
                "updated_by": row["updated_by"], "updated_at": row["updated_at"].isoformat(sep=" ", timespec="seconds")}

    def list_transfer_templates(self) -> list[dict[str, Any]]:
        return self._read(lambda cursor: [self._template_view(row) for row in self._template_rows(cursor)])

    def _check_template_accounts(self, cursor: Any, template: dict[str, Any]) -> None:
        accounts = self._transfer_accounts(cursor)
        content = template["content"]
        if template["kind"] == "mapping":
            source = content["source"]["account_code"]
            if source not in accounts:
                raise FinanceValidationError(f"转出科目 {source} 不存在。", code="ACCOUNT_NOT_FOUND")
            for index, target in enumerate(content["targets"], start=1):
                code = target["account_code"]
                if code and code not in accounts:
                    raise FinanceValidationError(f"第 {index} 行转入科目 {code} 不存在。", code="ACCOUNT_NOT_FOUND")
                if code and accounts[code]["is_group"]:
                    raise FinanceValidationError(f"第 {index} 行转入科目 {code} 有下级科目，只能选末级科目。", code="ACCOUNT_NOT_LEAF")
        elif template["kind"] in TAX_KINDS:
            for code, label, leaf in tax_accounts(template["kind"], content):
                if code not in accounts:
                    raise FinanceValidationError(f"{label} {code} 不存在。", code="ACCOUNT_NOT_FOUND")
                if leaf and accounts[code]["is_group"]:
                    raise FinanceValidationError(f"{label} {code} 有下级科目，只能选末级科目。", code="ACCOUNT_NOT_LEAF")
        elif template["kind"] == "asset_clearing":
            for field, label in _CLEARING_FIELDS.items():
                code = content[field]
                if code not in accounts or accounts[code]["is_group"]:
                    raise FinanceValidationError(f"{label} {code} 不存在或不是末级科目。", code="ACCOUNT_NOT_LEAF")
        elif template["kind"] == "formula":
            for index, line in enumerate(content["lines"], start=1):
                code = line["account_code"]
                if code not in accounts or accounts[code]["is_group"]:
                    raise FinanceValidationError(f"第 {index} 行科目 {code} 不存在或不是末级科目。", code="ACCOUNT_NOT_LEAF")
                for used in formula_accounts(parse_formula(line["formula"])):
                    if used not in accounts:
                        raise FinanceValidationError(f"第 {index} 行公式里的科目 {used} 不存在。", code="ACCOUNT_NOT_FOUND")
        party_ids = sorted({p for p in [t.get("party_id") for t in content.get("targets", [])]
                            + [line.get("party_id") for line in content.get("lines", [])] if p})
        if party_ids:
            cursor.execute(f"SELECT id FROM finance_parties WHERE id IN ({', '.join(['%s'] * len(party_ids))})", tuple(party_ids))
            if len(fetchall(cursor)) != len(party_ids):
                raise FinanceValidationError("所选往来单位不存在。", code="PARTY_NOT_FOUND")

    def save_transfer_template(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """Create a template (no ``id``) or change one (``id`` + ``expected_revision``); super administrator only."""

        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "结转模板只有超级管理员可以修改。", http_status=403)
        payload = payload if isinstance(payload, dict) else {}
        template_id = payload.get("id")
        if template_id is not None and (isinstance(template_id, bool) or not isinstance(template_id, int) or template_id <= 0):
            raise FinanceValidationError("模板编号无效。")
        revision = expected_revision(payload.get("expected_revision")) if template_id else None

        def work(cursor: Any) -> dict[str, Any]:
            if template_id is None:
                template = parse_transfer_template(payload)
                self._check_template_accounts(cursor, template)
                cursor.execute("SELECT COUNT(*) AS n FROM finance_transfer_templates")
                if int(fetchone(cursor)["n"]) >= MAX_TEMPLATES:
                    raise FinanceError("TEMPLATE_LIMIT", f"结转模板最多 {MAX_TEMPLATES} 个。")
                self._require_unique_template(cursor, template, None)
                cursor.execute(
                    "INSERT INTO finance_transfer_templates (code, name, kind, sort_order, is_active, summary, content_json, updated_by)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (template["code"], template["name"], template["kind"], template["sort_order"], int(template["is_active"]), template["summary"],
                     json_text(template["content"]), actor.label))
                new_id = int(cursor.lastrowid)
            else:
                cursor.execute("SELECT id, code, name, kind, is_builtin, revision FROM finance_transfer_templates WHERE id=%s FOR UPDATE",
                               (template_id,))
                row = fetchone(cursor)
                if row is None:
                    raise FinanceNotFoundError("结转模板不存在。", code="TRANSFER_TEMPLATE_NOT_FOUND")
                if int(row["revision"]) != revision:
                    raise FinanceError("FINANCE_REVISION_CONFLICT", "模板已被他人修改，请刷新后重试。")
                builtin = row["kind"] if row["is_builtin"] else None
                if not builtin and payload.get("kind") not in (None, row["kind"]):
                    raise FinanceValidationError("模板建好后不能改结转方式，请新建一个。")
                template = parse_transfer_template({**payload, "kind": row["kind"]} if not builtin else
                                                   {k: v for k, v in payload.items() if k != "kind"}, builtin_kind=builtin)
                if builtin:
                    template["name"], template["code"] = row["name"], row["code"]
                self._check_template_accounts(cursor, template)
                self._require_unique_template(cursor, template, template_id)
                cursor.execute(
                    "UPDATE finance_transfer_templates SET code=%s, name=%s, sort_order=%s, is_active=%s, summary=%s, content_json=%s,"
                    " updated_by=%s, revision=revision+1 WHERE id=%s",
                    (template["code"], template["name"], template["sort_order"], int(template["is_active"]), template["summary"],
                     json_text(template["content"]), actor.label, template_id))
                new_id = template_id
            row = next(r for r in self._template_rows(cursor) if int(r["id"]) == new_id)
            return self._template_view(row)

        return self._write(request_id=request_id, action="transfer_template.save", target_type="transfer_template",
                           target_id=template_id or "new", payload=payload, actor=actor, work=work)

    @staticmethod
    def _require_unique_template(cursor: Any, template: dict[str, Any], template_id: int | None) -> None:
        cursor.execute("SELECT code, name FROM finance_transfer_templates WHERE (code=%s OR name=%s) AND id<>%s",
                       (template["code"], template["name"], template_id or 0))
        for row in fetchall(cursor):
            if row["code"] == template["code"]:
                raise FinanceValidationError(f"模版编码 {template['code']} 已被使用。", code="TRANSFER_CODE_TAKEN")
            raise FinanceValidationError("已有同名结转模板。", code="TRANSFER_NAME_TAKEN")

    def delete_transfer_template(self, template_id: int, payload: dict[str, Any], *, request_id: Any,
                                 actor: FinanceActor) -> dict[str, Any]:
        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "结转模板只有超级管理员可以删除。", http_status=403)
        template_id = int(template_id)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT is_builtin, revision FROM finance_transfer_templates WHERE id=%s FOR UPDATE", (template_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("结转模板不存在。", code="TRANSFER_TEMPLATE_NOT_FOUND")
            if row["is_builtin"]:
                raise FinanceError("TRANSFER_TEMPLATE_BUILTIN", "系统模板不能删除，不用时可以停用。")
            if int(row["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "模板已被他人修改，请刷新后重试。")
            # 已生成的凭证保留；凭证上的 ref_id 仍指向原模板编号。
            cursor.execute("DELETE FROM finance_transfer_templates WHERE id=%s", (template_id,))
            return {"id": template_id, "deleted": True}

        return self._write(request_id=request_id, action="transfer_template.delete", target_type="transfer_template",
                           target_id=template_id, payload={"expected_revision": revision}, actor=actor, work=work)

    # ---------- measuring ----------
    @staticmethod
    def _transfer_rows(cursor: Any, month: str) -> list[dict[str, Any]]:
        """GL up to month end grouped by line key, bucket (before year / year before month / month) and own template."""

        start, end = month_bounds(month)
        year_start = dt.date(start.year, 1, 1)
        cursor.execute(
            "SELECT g.account_code, g.site_code, g.business_line, g.party_id, g.period_month, v.voucher_type='closing' AS closing,"
            " CASE WHEN v.ref_type=%s AND v.period_month=%s THEN v.ref_id END AS own,"
            " CASE WHEN g.posting_date < %s THEN 'old' WHEN g.posting_date < %s THEN 'year' ELSE 'month' END AS bucket,"
            " COALESCE(SUM(g.debit), 0) AS d, COALESCE(SUM(g.credit), 0) AS c"
            " FROM finance_gl_entries g JOIN finance_vouchers v ON v.id=g.voucher_id"
            " WHERE g.is_cancelled=0 AND g.posting_date <= %s"
            " GROUP BY g.account_code, g.site_code, g.business_line, g.party_id, g.period_month, closing, own, bucket",
            (REF_TYPE, month, year_start, start, end),
        )
        return [{**row, "d": Decimal(row["d"]), "c": Decimal(row["c"]), "closing": bool(row["closing"]),
                 "party_id": int(row["party_id"]) if row["party_id"] is not None else None} for row in fetchall(cursor)]

    @staticmethod
    def _leaves(accounts: dict[str, dict[str, Any]], code: str) -> list[str]:
        if not accounts[code]["is_group"]:
            return [code]
        return sorted(c for c, a in accounts.items() if c.startswith(code) and c != code and not a["is_group"])

    def _measure_template(self, template: dict[str, Any], month: str, rows: list[dict[str, Any]],
                          accounts: dict[str, dict[str, Any]], settings: dict[str, Any], tax_inputs: Any,
                          asset_inputs: Any = None, payroll_inputs: Any = None) -> dict[str, Any]:
        own_key = f"{int(template['id'])}:{month}"
        base = [r for r in rows if r["own"] != own_key]
        already: dict[Key, Decimal] = {}
        for r in rows:
            if r["own"] == own_key:
                key = (r["account_code"], r["site_code"], r["business_line"], r["party_id"])
                already[key] = already.get(key, ZERO) + r["d"] - r["c"]
        kind = template["kind"]
        offset = None
        if kind == "profit_loss":
            should = self._should_balances(base, accounts, [c for c, a in accounts.items()
                                                            if a["root_type"] == "profit_loss" and not a["is_group"]])
            offset = settings["current_profit_account"]
        elif kind == "year_end":
            should = self._should_balances(base, accounts, [settings["current_profit_account"]]) if month.endswith("-12") else {}
            offset = settings["retained_earnings_account"]
        elif kind in TAX_KINDS:
            self._check_template_accounts_known(template, accounts)
            if kind == "vat":
                should = should_vat(template["content"], base, accounts, self._leaves)
            elif kind == "surtax":
                should = should_surtax(template["content"], month, base, accounts, self._leaves)
            else:
                profit_ytd, opening_tax = tax_inputs(template["content"]["expense_account"])
                should = should_income_tax(template["content"], month, base, profit_ytd, opening_tax)
        elif kind == "depreciation":
            should = dict(asset_inputs()["lines"])
        elif kind == "payroll_accrual":
            should = dict(payroll_inputs())
        elif kind == "asset_clearing":
            should = self._should_asset_clearing(template["content"], base, accounts)
        elif kind == "mapping":
            should = self._should_mapping(template["content"], base, accounts)
        else:
            should = self._should_formula(template["content"], base, accounts)
        summary = (template["summary"] or KINDS[kind]).replace("{月份}", month).replace("{年份}", month[:4])
        if offset is None:
            diff = _signed_lines({k: should.get(k, ZERO) - already.get(k, ZERO) for k in set(should) | set(already)})
            line_summaries = self._formula_summaries(template) if kind == "formula" else {}
            proposals = [{"part": "all", "summary": summary, "lines": self._proposal_lines(diff, summary, line_summaries)}] if diff else []
            should_total = sum((v for v in should.values() if v > 0), ZERO)
            already_total = sum((v for v in already.values() if v > 0), ZERO)
            pending_total = sum((v for v in diff.values() if v > 0), ZERO)
        else:
            # Only the source accounts are compared; each part is balanced by its own 本年利润 / 未分配利润 line.
            sources = {k for k in set(should) | set(already) if k[0] != offset}
            diff = _signed_lines({k: should.get(k, ZERO) - already.get(k, ZERO) for k in sources})
            parts: dict[str, dict[Key, Decimal]] = {}
            separate = kind == "profit_loss" and template["content"].get("separate")
            for key, value in diff.items():
                part = ("income" if accounts[key[0]]["normal_balance"] == "credit" else "expense") if separate else "all"
                parts.setdefault(part, {})[key] = value
            proposals = []
            for part in ("income", "expense", "all"):
                if part not in parts:
                    continue
                lines = dict(parts[part])
                net = sum(lines.values(), ZERO)
                if net:
                    lines[(offset, None, None, None)] = -net
                label = {"income": f"{summary}（收入）", "expense": f"{summary}（支出）", "all": summary}[part]
                proposals.append({"part": part, "summary": label, "lines": self._proposal_lines(lines, label, {})})
            should_total = sum((abs(v) for k, v in should.items() if k[0] != offset), ZERO)
            already_total = sum((abs(v) for k, v in already.items() if k[0] != offset), ZERO)
            pending_total = sum((abs(v) for v in diff.values()), ZERO)
        return {"should_total": amount_text(should_total), "already_total": amount_text(already_total),
                "pending_total": amount_text(pending_total), "proposals": proposals}

    @staticmethod
    def _should_asset_clearing(content: dict[str, Any], base: list[dict[str, Any]], accounts: dict[str, dict[str, Any]]) -> dict[Key, Decimal]:
        """1606 月末余额转出：借方余额（净损失）转营业外支出，贷方余额（净收益）转营业外收入."""

        for field, label in _CLEARING_FIELDS.items():
            if content[field] not in accounts or accounts[content[field]]["is_group"]:
                raise FinanceValidationError(f"{label} {content[field]} 不存在或不是末级科目，请在“规则设置”里重新选择。")
        clearing = content["clearing_account"]
        balance = sum((r["d"] - r["c"] for r in base if r["account_code"] == clearing), ZERO)
        if not balance:
            return {}
        target = content["loss_account"] if balance > 0 else content["gain_account"]
        return {(clearing, None, None, None): -balance, (target, None, None, None): balance}

    @staticmethod
    def _check_template_accounts_known(template: dict[str, Any], accounts: dict[str, dict[str, Any]]) -> None:
        for code, label, leaf in tax_accounts(template["kind"], template["content"]):
            if code not in accounts or (leaf and accounts[code]["is_group"]):
                raise FinanceValidationError(f"{label} {code} 不存在或不是末级科目，请在“规则设置”里重新选择。")

    @staticmethod
    def _should_balances(base: list[dict[str, Any]], accounts: dict[str, dict[str, Any]], codes: list[str]) -> dict[Key, Decimal]:
        """Move each account's month-end balance out (per party for accounts that need one); dims are dropped."""

        wanted = set(codes)
        nets: dict[Key, Decimal] = {}
        for r in base:
            if r["account_code"] in wanted:
                party = r["party_id"] if accounts[r["account_code"]]["requires_party"] else None
                key = (r["account_code"], None, None, party)
                nets[key] = nets.get(key, ZERO) + r["d"] - r["c"]
        return _signed_lines({key: -net for key, net in nets.items()})

    def _should_mapping(self, content: dict[str, Any], base: list[dict[str, Any]],
                        accounts: dict[str, dict[str, Any]]) -> dict[Key, Decimal]:
        source = content["source"]
        if source["account_code"] not in accounts:
            raise FinanceValidationError(f"转出科目 {source['account_code']} 已不存在。")
        result: dict[Key, Decimal] = {}

        def add(key: Key, value: Decimal) -> None:
            result[key] = result.get(key, ZERO) + value

        for leaf in self._leaves(accounts, source["account_code"]):
            account = accounts[leaf]
            amounts: dict[int | None, Decimal] = {}
            for r in base:
                if r["account_code"] != leaf:
                    continue
                if (source["filter"] == "no_site" and r["site_code"]) or (source["filter"] == "no_business_line" and r["business_line"]):
                    continue
                party = r["party_id"] if account["requires_party"] else None
                if source["value"] == "balance":
                    net = r["d"] - r["c"]
                    amount = net if account["normal_balance"] == "debit" else -net
                elif r["bucket"] != "month":
                    continue
                else:
                    amount = r["d"] if source["value"] == "period_debit" else r["c"]
                amounts[party] = amounts.get(party, ZERO) + amount
            # The source line takes the side opposite to what is moved out.
            out_side_credit = source["value"] == "period_debit" or (source["value"] == "balance" and account["normal_balance"] == "debit")
            for party, amount in sorted(amounts.items(), key=lambda item: (item[0] is not None, item[0] or 0)):
                amount = _cent(amount)
                if not amount:
                    continue
                source_net = -amount if out_side_credit else amount  # debit-positive
                add((leaf, None, None, party), source_net)
                moved, targets = -source_net, content["targets"]
                remaining = moved
                for index, target in enumerate(targets):
                    # The rounding remainder goes to the last target so the voucher balances.
                    share = remaining if index == len(targets) - 1 else _cent(moved * Decimal(target["ratio"]) / HUNDRED)
                    remaining -= share
                    code = target["account_code"] or leaf
                    target_party = (party if code == leaf else target.get("party_id")) if accounts[code]["requires_party"] else None
                    add((code, target["site_code"], target["business_line"], target_party), share)
        return _signed_lines(result)

    @staticmethod
    def _formula_summaries(template: dict[str, Any]) -> dict[Key, str]:
        return {(line["account_code"], line["site_code"], line["business_line"], line["party_id"]): line["summary"]
                for line in template["content"]["lines"] if line["summary"]}

    def _should_formula(self, content: dict[str, Any], base: list[dict[str, Any]],
                        accounts: dict[str, dict[str, Any]]) -> dict[Key, Decimal]:
        cache: dict[tuple[str, str], Decimal] = {}

        def fetch(function: str, code: str) -> Decimal:
            if (function, code) in cache:
                return cache[(function, code)]
            if code not in accounts:
                raise FinanceValidationError(f"公式里的科目 {code} 已不存在。")
            leaves = set(self._leaves(accounts, code))
            normal_debit = accounts[code]["normal_balance"] == "debit"
            total = ZERO
            for r in base:
                if r["account_code"] not in leaves:
                    continue
                if function == "期末余额" or (function == "本年累计净额" and r["bucket"] != "old") or (
                        function == "本期净额" and r["bucket"] == "month"):
                    total += (r["d"] - r["c"]) if normal_debit else (r["c"] - r["d"])
                elif function == "本期借方" and r["bucket"] == "month":
                    total += r["d"]
                elif function == "本期贷方" and r["bucket"] == "month":
                    total += r["c"]
            cache[(function, code)] = total
            return total

        result: dict[Key, Decimal] = {}
        balancing_key = None
        for line in content["lines"]:
            key = (line["account_code"], line["site_code"], line["business_line"], line["party_id"])
            tree = parse_formula(line["formula"])
            if tree == BALANCING:
                balancing_key = key
                continue
            amount = _cent(evaluate(tree, fetch))
            result[key] = result.get(key, ZERO) + (amount if line["direction"] == "debit" else -amount)
        if balancing_key is not None:
            result[balancing_key] = result.get(balancing_key, ZERO) - sum(result.values(), ZERO)
        return _signed_lines(result)

    def _proposal_lines(self, lines: dict[Key, Decimal], summary: str, summaries: dict[Key, str]) -> list[dict[str, Any]]:
        # Debit lines first, then credit, each by account code: the order an accountant writes them.
        ordered = sorted(lines.items(), key=lambda item: (item[1] < 0, item[0][0], item[0][1] or "", item[0][2] or "", item[0][3] or 0))
        return [{"account_code": key[0], "summary": summaries.get(key, summary), "site_code": key[1], "business_line": key[2],
                 "party_id": key[3], "debit": amount_text(value) if value > 0 else "", "credit": amount_text(-value) if value < 0 else ""}
                for key, value in ordered]

    @staticmethod
    def _own_vouchers(cursor: Any, template_id: int, month: str, *, lock: str = "") -> list[dict[str, Any]]:
        cursor.execute(
            "SELECT id, voucher_no, status, revision, reviewed_at, total_debit FROM finance_vouchers"
            f" WHERE ref_type=%s AND ref_id=%s AND status='submitted' ORDER BY id {lock}",
            (REF_TYPE, f"{template_id}:{month}"))
        return fetchall(cursor)

    @staticmethod
    def _basis(template: dict[str, Any], vouchers: list[dict[str, Any]]) -> str:
        text = json_text({"template": [int(template["id"]), int(template["revision"])],
                          "vouchers": [[int(v["id"]), int(v["revision"])] for v in vouchers]})
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _income_tax_inputs(self, cursor: Any, month: str) -> Any:
        """(本年累计利润总额, 期初录入的本年所得税) for the 计提所得税 template, computed once on demand."""

        start, end = month_bounds(month)
        cache: dict[str, Any] = {}

        def inputs(expense_account: str) -> tuple[Decimal, Decimal]:
            if "profit" not in cache:
                accounts = self._accounts_with_lines(cursor)
                amounts = self._profit_loss_amounts(cursor, dt.date(start.year, 1, 1), end, accounts, year_to_date=True)
                lines, _ = self._profit_loss_lines(amounts)
                cache["profit"] = next(line["amount"] for line in lines if line["key"] == "total_profit")
                cache["opening"] = self._opening_ytd(cursor, start.year)
            debit, credit = cache["opening"].get(expense_account, (ZERO, ZERO))
            return cache["profit"], debit - credit

        return inputs

    def _measure_all(self, cursor: Any, month: str, selected: set[int] | None = None) -> list[dict[str, Any]]:
        """Every template with its vouchers of the month; amounts only for ``selected`` (None = all)."""

        settings = self._load_settings(cursor)
        accounts = self._transfer_accounts(cursor)
        rows: list[dict[str, Any]] | None = None
        tax_inputs = self._income_tax_inputs(cursor, month)
        asset_cache: dict[str, Any] = {}

        def asset_inputs() -> dict[str, Any]:
            if "due" not in asset_cache:
                asset_cache["due"] = self._depreciation_due(cursor, month)
            return asset_cache["due"]

        def payroll_inputs() -> dict[Key, Decimal]:
            if "payroll" not in asset_cache:
                asset_cache["payroll"] = self._payroll_accrual_should(cursor, month)
            return asset_cache["payroll"]

        result = []
        for template in self._template_rows(cursor):
            view = self._template_view(template)
            vouchers = self._own_vouchers(cursor, int(template["id"]), month)
            view["vouchers"] = [{"id": int(v["id"]), "voucher_no": v["voucher_no"], "reviewed": bool(v["reviewed_at"]),
                                 "amount": amount_text(v["total_debit"])} for v in vouchers]
            view["basis"] = self._basis(template, vouchers)
            view["applicable"] = applicable(template["kind"], template["content"], month)
            view.update({"measured": False, "should_total": None, "already_total": None, "pending_total": None, "proposals": [],
                         "error": None})
            if selected is None or int(template["id"]) in selected:
                if rows is None:
                    rows = self._transfer_rows(cursor, month)
                view["measured"] = True
                try:
                    view.update(self._measure_template(template, month, rows, accounts, settings, tax_inputs, asset_inputs,
                                                             payroll_inputs))
                except FinanceValidationError as exc:
                    view["error"] = exc.message
            result.append(view)
        return result

    def measure_transfers(self, month: Any, template_ids: Any = None) -> dict[str, Any]:
        """``template_ids`` None measures every template; a list measures only those (an empty list measures none)."""

        month = parse_month(month)
        start, end = month_bounds(month)
        selected = None
        if template_ids is not None:
            if (not isinstance(template_ids, list) or len(template_ids) > MAX_TEMPLATES
                    or any(isinstance(i, bool) or not isinstance(i, int) or i <= 0 for i in template_ids)):
                raise FinanceValidationError("要测算的模板无效。")
            selected = set(template_ids)

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT status FROM finance_periods WHERE period_month=%s", (month,))
            period = fetchone(cursor)
            return {"month": month, "posting_date": end.isoformat(), "period_status": period["status"] if period else "open",
                    "templates": self._measure_all(cursor, month, selected)}

        return self._read(work)

    # ---------- generating ----------
    def generate_transfer(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """Save the (possibly edited) proposal of one template as an ordinary 未审核 voucher.

        ``basis`` is the token the page measured with: if any transfer voucher of this
        template and month was made, changed or removed since, the save is refused so
        the person measures again (another person may have transferred already).
        """

        if not isinstance(payload, dict) or set(payload) - {"template_id", "month", "basis", "voucher"}:
            raise FinanceValidationError("生成凭证的请求内容无效。")
        template_id = payload.get("template_id")
        if isinstance(template_id, bool) or not isinstance(template_id, int) or template_id <= 0:
            raise FinanceValidationError("结转模板无效。")
        month = parse_month(payload.get("month"))
        basis = str(payload.get("basis") or "")
        raw_voucher = payload.get("voucher")
        if not isinstance(raw_voucher, dict) or set(raw_voucher) - {"posting_date", "summary", "attachment_count", "lines"}:
            raise FinanceValidationError("凭证内容无效。")
        voucher = parse_voucher({**raw_voucher, "voucher_type": "manual", "post": True})
        if voucher["period_month"] != month:
            raise FinanceValidationError(f"结转凭证的日期要在 {month} 内。", code="TRANSFER_DATE_OUTSIDE_MONTH")

        def work(cursor: Any) -> dict[str, Any]:
            self._load_settings(cursor, lock="FOR SHARE")
            cursor.execute("SELECT id, name, kind, is_active, content_json, revision FROM finance_transfer_templates WHERE id=%s"
                           " FOR UPDATE", (template_id,))
            template = fetchone(cursor)
            if template is None:
                raise FinanceNotFoundError("结转模板不存在。", code="TRANSFER_TEMPLATE_NOT_FOUND")
            if not template["is_active"]:
                raise FinanceError("TRANSFER_TEMPLATE_INACTIVE", "结转模板已停用。")
            content = template["content_json"]
            content = json.loads(content) if isinstance(content, (str, bytes)) else (content or {})
            if not applicable(template["kind"], content, month):
                raise FinanceError("TRANSFER_NOT_THIS_MONTH", "这个模板本月不用做（年末结转只在 12 月，按季计提只在季末月）。")
            if self._basis(template, self._own_vouchers(cursor, template_id, month, lock="FOR UPDATE")) != basis:
                raise FinanceError("TRANSFER_BASIS_CHANGED", "测算后这个模板的结转凭证有变化（可能别人已生成），请重新测算。",
                                   http_status=409)
            self._require_not_before_start(cursor, voucher)
            self._require_known_accounts(cursor, voucher)
            voucher["voucher_type"] = "closing" if template["kind"] in CLOSING_KINDS else "transfer"
            due = self._depreciation_due(cursor, month, lock="FOR UPDATE") if template["kind"] == "depreciation" else None
            if template["kind"] == "payroll_accrual":
                self._check_payroll_accrual(cursor, month, voucher)
            voucher_id = self._insert_draft(cursor, voucher, request_id_value, actor, ref_type=REF_TYPE, ref_id=f"{template_id}:{month}")
            posted = self._submit_in_tx(cursor, voucher_id, actor)
            if due is not None:
                self._record_depreciation(cursor, voucher, due, voucher_id)
            return posted

        request_id_value = parse_request_id(request_id)
        comparable = {"template_id": template_id, "month": month, "basis": basis, "posting_date": voucher["posting_date"].isoformat(),
                      "summary": voucher["summary"], "attachment_count": voucher["attachment_count"],
                      "lines": [{**line, "debit": format(line["debit"], "f"), "credit": format(line["credit"], "f")}
                                for line in voucher["lines"]]}
        return self._write(request_id=request_id_value, action="transfer.generate", target_type="transfer_template", target_id=template_id,
                           payload=comparable, actor=actor, work=work)

    @staticmethod
    def _record_depreciation(cursor: Any, voucher: dict[str, Any], due: dict[str, Any], voucher_id: int) -> None:
        """计提折旧凭证的金额要与卡片一致（按科目核对），再把每张卡片这次计提记下来."""

        if due["later_months"]:
            raise FinanceError("ASSET_DEPRECIATED", "卡片 " + "、".join(due["later_months"][:5]) + " 之后的月份已生成折旧，请先处理那些月份。")
        expected: dict[str, Decimal] = {}
        pending_lines: dict[str, Decimal] = {}
        cursor.execute("SELECT id, expense_account, accum_account FROM finance_assets")
        accounts = {int(r["id"]): r for r in fetchall(cursor)}
        for asset_id, amount in due["pending"].items():
            row = accounts[asset_id]
            pending_lines[row["expense_account"]] = pending_lines.get(row["expense_account"], ZERO) + amount
            pending_lines[row["accum_account"]] = pending_lines.get(row["accum_account"], ZERO) - amount
        for line in voucher["lines"]:
            expected[line["account_code"]] = expected.get(line["account_code"], ZERO) + line["debit"] - line["credit"]
        if {k: v for k, v in expected.items() if v} != {k: v for k, v in pending_lines.items() if v}:
            raise FinanceError("ASSET_DEPRECIATION_MISMATCH", "计提折旧凭证各科目的金额要与卡片算出的一致；要改金额请先改卡片（变动），再重新测算。")
        cursor.executemany("INSERT INTO finance_asset_depreciation (asset_id, period_month, amount, voucher_id) VALUES (%s, %s, %s, %s)",
                           [(asset_id, voucher["period_month"], format(amount, "f"), voucher_id) for asset_id, amount in due["pending"].items()])

    # ---------- close checks ----------
    def _transfer_checks(self, cursor: Any, month: str) -> list[dict[str, Any]]:
        """Blocking: 损益 leaves are zero at month end (and, in December, 本年利润 too); a reminder for other templates."""

        _, end = month_bounds(month)
        settings = self._load_settings(cursor)
        cursor.execute(
            "SELECT g.account_code, a.name, COALESCE(SUM(g.debit - g.credit), 0) AS net FROM finance_gl_entries g"
            " JOIN finance_accounts a ON a.code=g.account_code WHERE g.is_cancelled=0 AND g.posting_date <= %s"
            " AND (a.root_type='profit_loss' OR g.account_code=%s) GROUP BY g.account_code, a.name HAVING net <> 0 ORDER BY g.account_code",
            (end, settings["current_profit_account"]))
        rows = fetchall(cursor)
        pl = [f"{r['account_code']} {r['name']}" for r in rows if r["account_code"] != settings["current_profit_account"]]
        checks = [{"key": "profit_loss_transferred", "group": "transfer", "label": "损益科目已结转（余额为 0）", "ok": not pl, "blocking": True,
                   "detail": ("未结转：" + "、".join(pl[:5]) + (f" 等 {len(pl)} 个" if len(pl) > 5 else "")
                              + "。请在“期末结转”页生成结转损益凭证") if pl else ""}]
        if month.endswith("-12"):
            left = next((Decimal(r["net"]) for r in rows if r["account_code"] == settings["current_profit_account"]), ZERO)
            checks.append({"key": "year_end_transferred", "group": "transfer", "label": "本年利润已转入未分配利润", "ok": left == 0, "blocking": True,
                           "detail": f"本年利润余额 {abs(left):.2f}，请在“期末结转”页生成年末结转凭证" if left else ""})
        # One reminder per active template that applies this month (税金计提、自定义结转).
        for template in self._measure_all(cursor, month):
            if not template["is_active"] or template["kind"] in CLOSING_KINDS or not template["applicable"]:
                continue
            if template["error"]:
                detail = template["error"]
            elif template["proposals"]:
                detail = f"还有 {Decimal(template['pending_total']):.2f} 没生成凭证"
            else:
                detail = "已生成" if template["vouchers"] else "本月不用生成"
            checks.append({"key": f"transfer_{template['id']}", "group": "transfer", "label": template["name"],
                           "ok": not (template["error"] or template["proposals"]), "blocking": False, "detail": detail})
        return checks
