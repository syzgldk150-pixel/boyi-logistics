"""结账检查的分组与提醒项（财务第②期，2026-12-05 用户对照好会计结账页定）.

结账页先“马上检查”，结果分五组，每组“共有 N 项类目，其中 M 项有风险”：

- ``assets`` 资产类科目余额：所设资产科目（上级科目看各末级）月末不能是赤字（贷方余额）。
- ``transfer`` 期末结转：损益已转平（拦）、12 月本年利润已转平（拦）、各税金/自定义模板是否已生成（提醒）。
- ``aging`` 往来挂账超过一年：要求往来单位的科目，按单位余额不为 0 且最近一次发生超过所设天数。
- ``expense`` 费用控制及纳税调整（本年累计，提醒外账做纳税调整）：业务招待费按发生额 60% 且不超过收入 5‰、
  广告费不超过收入 15%、职工福利费不超过工资 14%、职工教育经费不超过工资 8%。
- ``other`` 其他异常：原有的来源、流水、审核、试算平衡等检查，加作废凭证（提醒）、标错凭证（拦）。

拦结账的条件写死在代码里；提醒项的科目和比例存在 ``finance_close_rules``，超级管理员可改。
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import FinanceActor, expected_revision, month_bounds, parse_account_code

ZERO = Decimal("0")
HUNDRED = Decimal("100")
CHECK_GROUPS = (("assets", "资产类科目余额"), ("transfer", "期末结转"), ("aging", "往来挂账超过一年"),
                ("expense", "费用控制及纳税调整"), ("other", "其他异常"))
MAX_AGING_ITEMS = 50
_RULE_FIELDS = {"asset_accounts", "aging_days", "revenue_accounts", "wage_accounts", "entertainment_account",
                "entertainment_ratio", "entertainment_revenue_permille", "advertising_account", "advertising_percent",
                "welfare_account", "welfare_percent", "education_account", "education_percent"}
_PERCENT_FIELDS = {"entertainment_ratio": ("招待费扣除比例", HUNDRED), "entertainment_revenue_permille": ("招待费收入千分比", Decimal("1000")),
                   "advertising_percent": ("广告费收入比例", HUNDRED), "welfare_percent": ("福利费工资比例", HUNDRED),
                   "education_percent": ("教育经费工资比例", HUNDRED)}
_SINGLE_ACCOUNTS = {"entertainment_account": "业务招待费科目", "advertising_account": "广告费科目",
                    "welfare_account": "职工福利费科目", "education_account": "职工教育经费科目"}
_ACCOUNT_LISTS = {"asset_accounts": "检查赤字的资产科目", "revenue_accounts": "收入科目", "wage_accounts": "工资科目"}


def _money(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}"


def _item(key: str, group: str, label: str, ok: bool, detail: str = "", *, blocking: bool = False) -> dict[str, Any]:
    return {"key": key, "group": group, "label": label, "ok": bool(ok), "blocking": blocking, "detail": detail}


def parse_close_rules(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) - _RULE_FIELDS or set(_RULE_FIELDS) - set(payload):
        raise FinanceValidationError("结账检查设置无效。")
    rules: dict[str, Any] = {}
    for field, label in _ACCOUNT_LISTS.items():
        raw = payload[field]
        if not isinstance(raw, list) or len(raw) > 30:
            raise FinanceValidationError(f"{label}最多 30 个。")
        codes = [parse_account_code(code) for code in raw]
        if len(set(codes)) != len(codes):
            raise FinanceValidationError(f"{label}有重复。")
        rules[field] = codes
    for field, label in _SINGLE_ACCOUNTS.items():
        rules[field] = parse_account_code(payload[field]) if payload[field] else ""
    days = payload["aging_days"]
    if isinstance(days, bool) or not isinstance(days, int) or not 30 <= days <= 3650:
        raise FinanceValidationError("往来挂账天数应在 30–3650 天之间。")
    rules["aging_days"] = days
    for field, (label, upper) in _PERCENT_FIELDS.items():
        try:
            value = Decimal(str(payload[field]).strip())
        except Exception:
            raise FinanceValidationError(f"{label}无效。") from None
        if not value.is_finite() or value < 0 or value > upper or value != value.quantize(Decimal("0.01")):
            raise FinanceValidationError(f"{label}应在 0–{upper.normalize():f} 之间，最多两位小数。")
        rules[field] = format(value.normalize(), "f")
    return rules


class CloseChecksMixin:
    # ---------- settings ----------
    @staticmethod
    def _close_rules(cursor: Any, *, lock: str = "") -> dict[str, Any]:
        cursor.execute(f"SELECT content_json, revision, updated_by, updated_at FROM finance_close_rules WHERE id=1 {lock}")
        row = fetchone(cursor)
        if row is None:
            raise FinanceError("CLOSE_RULES_MISSING", "结账检查设置缺失，请先执行数据库迁移 104。", http_status=500)
        content = row["content_json"]
        content = json.loads(content) if isinstance(content, (str, bytes)) else content
        return {"rules": content, "revision": int(row["revision"]), "updated_by": row["updated_by"],
                "updated_at": row["updated_at"].isoformat(sep=" ", timespec="seconds")}

    def get_close_rules(self) -> dict[str, Any]:
        return self._read(lambda cursor: self._close_rules(cursor))

    def save_close_rules(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        if not actor.is_super_admin:
            raise FinanceError("SUPER_ADMIN_REQUIRED", "结账检查设置只有超级管理员可以修改。", http_status=403)
        if not isinstance(payload, dict) or set(payload) - {"rules", "expected_revision"}:
            raise FinanceValidationError("结账检查设置无效。")
        revision = expected_revision(payload.get("expected_revision"))
        rules = parse_close_rules(payload.get("rules"))

        def work(cursor: Any) -> dict[str, Any]:
            current = self._close_rules(cursor, lock="FOR UPDATE")
            if current["revision"] != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "设置已被他人修改，请刷新后重试。")
            cursor.execute("SELECT code FROM finance_accounts")
            known = {row["code"] for row in fetchall(cursor)}
            used = [c for field in _ACCOUNT_LISTS for c in rules[field]] + [rules[f] for f in _SINGLE_ACCOUNTS if rules[f]]
            missing = sorted({c for c in used if c not in known})
            if missing:
                raise FinanceValidationError("科目不存在：" + "、".join(missing), code="ACCOUNT_NOT_FOUND")
            cursor.execute("UPDATE finance_close_rules SET content_json=%s, updated_by=%s, revision=revision+1 WHERE id=1",
                           (json_text(rules), actor.label))
            return self._close_rules(cursor)

        return self._write(request_id=request_id, action="close_rules.save", target_type="close_rules", target_id=1,
                           payload={"rules": rules, "expected_revision": revision}, actor=actor, work=work)

    # ---------- checks ----------
    def _grouped_checks(self, cursor: Any, month: str) -> list[dict[str, Any]]:
        """Reminder checks of the 资产 / 往来 / 费用 groups and 作废、标错 of 其他异常."""

        rules = self._close_rules(cursor)["rules"]
        _, end = month_bounds(month)
        cursor.execute("SELECT code, name, parent_code, is_group, normal_balance, requires_party FROM finance_accounts")
        accounts = {row["code"]: row for row in fetchall(cursor)}

        def leaves(code: str) -> list[str]:
            if code not in accounts:
                return []
            if not accounts[code]["is_group"]:
                return [code]
            return sorted(c for c, a in accounts.items() if c.startswith(code) and c != code and not a["is_group"])

        checks: list[dict[str, Any]] = []
        # 资产类科目余额
        cursor.execute("SELECT account_code, COALESCE(SUM(debit - credit), 0) AS net FROM finance_gl_entries"
                       " WHERE is_cancelled=0 AND posting_date <= %s GROUP BY account_code", (end,))
        balances = {row["account_code"]: Decimal(row["net"]) for row in fetchall(cursor)}
        for code in rules["asset_accounts"]:
            if code not in accounts:
                checks.append(_item(f"asset_{code}", "assets", code, False, "科目不存在，请在结账检查设置里修改"))
                continue
            negative = [f"{leaf} {accounts[leaf]['name']} {_money(balances[leaf])}" for leaf in leaves(code)
                        if balances.get(leaf, ZERO) < 0]
            checks.append(_item(f"asset_{code}", "assets", accounts[code]["name"], not negative,
                                ("赤字：" + "；".join(negative[:3])) if negative else "无赤字"))
        # 往来挂账超过 N 天
        cutoff = end - dt.timedelta(days=int(rules["aging_days"]))
        party_codes = [c for c, a in accounts.items() if a["requires_party"] and not a["is_group"]]
        if party_codes:
            cursor.execute(
                "SELECT g.account_code, g.party_id, p.name AS party_name, COALESCE(SUM(g.debit - g.credit), 0) AS net,"
                " MAX(g.posting_date) AS last_date FROM finance_gl_entries g LEFT JOIN finance_parties p ON p.id=g.party_id"
                f" WHERE g.is_cancelled=0 AND g.posting_date <= %s AND g.account_code IN ({', '.join(['%s'] * len(party_codes))})"
                " GROUP BY g.account_code, g.party_id, p.name HAVING net <> 0 AND last_date < %s ORDER BY last_date LIMIT %s",
                (end, *party_codes, cutoff, MAX_AGING_ITEMS + 1))
            for row in fetchall(cursor)[:MAX_AGING_ITEMS]:
                account = accounts[row["account_code"]]
                net = Decimal(row["net"]) * (1 if account["normal_balance"] == "debit" else -1)
                checks.append(_item(f"aging_{row['account_code']}_{row['party_id'] or 0}", "aging",
                                    f"{account['name']} · {row['party_name'] or '未指定单位'}", False,
                                    f"余额 {_money(net)}，最近一次发生 {row['last_date'].isoformat()}"))
        checks.extend(self._expense_checks(cursor, month, rules, accounts, leaves))
        # 其他异常：作废、标错
        cursor.execute("SELECT voucher_no FROM finance_vouchers WHERE status='cancelled' AND period_month=%s ORDER BY voucher_no", (month,))
        voided = [row["voucher_no"] or "未编号" for row in fetchall(cursor)]
        checks.append(_item("voided_vouchers", "other", "作废凭证", not voided,
                            (f"作废 {len(voided)} 张：" + "、".join(voided[:5])) if voided else "无作废凭证"))
        cursor.execute("SELECT voucher_no, error_note FROM finance_vouchers WHERE status='submitted' AND period_month=%s"
                       " AND error_flagged_at IS NOT NULL ORDER BY voucher_no", (month,))
        flagged = fetchall(cursor)
        checks.append(_item("flagged_vouchers", "other", "标错凭证", not flagged,
                            ("标错未处理：" + "；".join(f"{r['voucher_no']}（{r['error_note']}）" for r in flagged[:5])
                             + "。改好后在凭证上取消标错") if flagged else "无标错凭证", blocking=True))
        return checks

    def _expense_checks(self, cursor: Any, month: str, rules: dict[str, Any], accounts: dict[str, dict[str, Any]],
                        leaves: Any) -> list[dict[str, Any]]:
        start, end = month_bounds(month)
        cursor.execute(
            "SELECT g.account_code, COALESCE(SUM(g.debit - g.credit), 0) AS net FROM finance_gl_entries g"
            " JOIN finance_vouchers v ON v.id=g.voucher_id WHERE g.is_cancelled=0 AND v.voucher_type <> 'closing'"
            " AND g.posting_date BETWEEN %s AND %s GROUP BY g.account_code", (dt.date(start.year, 1, 1), end))
        nets = {row["account_code"]: Decimal(row["net"]) for row in fetchall(cursor)}
        for code, (debit, credit) in self._opening_ytd(cursor, start.year).items():
            nets[code] = nets.get(code, ZERO) + debit - credit

        def debit_total(codes: list[str]) -> Decimal:
            return sum((nets.get(leaf, ZERO) for code in codes for leaf in leaves(code)), ZERO)

        revenue = -debit_total(rules["revenue_accounts"])
        wages = debit_total(rules["wage_accounts"])
        checks = []

        def add(key: str, account_field: str, amount_label: str, limit: Decimal, basis: str, deductible: Decimal | None = None) -> None:
            code = rules[account_field]
            if not code or code not in accounts:
                return
            spent = debit_total([code])
            if spent <= 0:
                return
            allowed = min(spent, limit) if deductible is None else min(deductible, limit)
            over = spent - allowed
            detail = f"本年 {_money(spent)}，{basis}可扣 {_money(allowed)}"
            detail += f"，需纳税调增 {_money(over)}" if over > 0 else "，未超限额"
            checks.append(_item(key, "expense", amount_label, over <= 0, detail))

        add("entertainment", "entertainment_account", "业务招待费",
            revenue * Decimal(rules["entertainment_revenue_permille"]) / Decimal("1000"),
            f"按发生额 {rules['entertainment_ratio']}% 且不超过收入 {rules['entertainment_revenue_permille']}‰，",
            deductible=debit_total([rules["entertainment_account"]]) * Decimal(rules["entertainment_ratio"]) / HUNDRED
            if rules["entertainment_account"] in accounts else None)
        add("advertising", "advertising_account", "广告费", revenue * Decimal(rules["advertising_percent"]) / HUNDRED,
            f"不超过收入 {rules['advertising_percent']}%，")
        add("welfare", "welfare_account", "职工福利费", wages * Decimal(rules["welfare_percent"]) / HUNDRED,
            f"不超过工资 {rules['welfare_percent']}%，")
        add("education", "education_account", "职工教育经费", wages * Decimal(rules["education_percent"]) / HUNDRED,
            f"不超过工资 {rules['education_percent']}%，")
        return checks
