"""税金计提的系统结转模板（财务第②期，2026-12-05 用户定，参考好会计“计提税金/计提所得税”实拍）.

报税归外账会计，这里只把税金算进账（成本）里：

- ``vat`` 计提增值税（小规模纳税人）：收入按含税金额入账，按征收率把增值税从本月收入里拆出：
  每个收入末级科目（按网点、业务线分开）借 本月净收入 × 征收率 ÷ (1 + 征收率)，贷 应交增值税。
- ``surtax`` 计提附加税：计税基数 = 基数科目本期（按季时为本季）贷方发生额，
  借 税金及附加，按各项比率贷 应交城建税 / 教育费附加 / 地方教育附加（默认六税两费减半后的比率）。
- ``income_tax`` 计提所得税（按季，季末月做）：按本年累计利润总额算出本年应计所得税，
  减去本年已计提（所得税费用本年借方净额，不含本模板本月凭证），差额借 所得税费用、贷 应交所得税。
  小微企业标准：利润在分档上限内逐档按“计入比例 × 税率”累进；超过最后一档上限即不是小微企业，
  全部利润按 over_ratio × over_rate 计算。固定税率：全部利润 × 税率。

比率、科目、计提频率都由超级管理员在“规则设置”里改。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from shared.finance.errors import FinanceValidationError
from shared.finance.models import parse_account_code, optional_text

ZERO = Decimal("0")
CENT = Decimal("0.01")
HUNDRED = Decimal("100")
FREQUENCIES = {"month": "按月计提", "quarter": "按季计提"}
INCOME_TAX_METHODS = {"small": "按小微企业标准计提", "fixed": "按固定税率计提"}
MAX_ACCOUNTS = 20
MAX_ITEMS = 10
MAX_BRACKETS = 5

Key = tuple[str, str | None, str | None, int | None]


def _cent(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _percent(raw: Any, label: str, *, allow_zero: bool = True, upper: Decimal = HUNDRED) -> str:
    try:
        value = Decimal(str(raw).strip())
    except Exception:
        raise FinanceValidationError(f"{label}无效。") from None
    if not value.is_finite() or value < 0 or (value == 0 and not allow_zero) or value > upper or value != value.quantize(Decimal("0.0001")):
        raise FinanceValidationError(f"{label}应在 0–{upper.normalize():f} 之间，最多四位小数。")
    return format(value.normalize(), "f")


def _amount_limit(raw: Any, label: str) -> str:
    try:
        value = Decimal(str(raw).strip())
    except Exception:
        raise FinanceValidationError(f"{label}无效。") from None
    if not value.is_finite() or value <= 0 or value != value.quantize(CENT):
        raise FinanceValidationError(f"{label}应为大于 0 的金额。")
    return format(value.normalize(), "f")


def _codes(raw: Any, label: str) -> list[str]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_ACCOUNTS:
        raise FinanceValidationError(f"请选择{label}（1–{MAX_ACCOUNTS} 个）。")
    codes = [parse_account_code(code) for code in raw]
    if len(set(codes)) != len(codes):
        raise FinanceValidationError(f"{label}有重复。")
    return codes


def parse_tax_content(kind: str, content: dict[str, Any]) -> dict[str, Any]:
    if kind == "vat":
        if set(content) - {"rate", "income_accounts", "payable_account"}:
            raise FinanceValidationError("计提增值税选项无效。")
        return {"rate": _percent(content.get("rate"), "征收率", allow_zero=False),
                "income_accounts": _codes(content.get("income_accounts"), "计税收入科目"),
                "payable_account": parse_account_code(content.get("payable_account"))}
    if kind == "surtax":
        if set(content) - {"frequency", "base_accounts", "expense_account", "items"}:
            raise FinanceValidationError("计提附加税选项无效。")
        frequency = content.get("frequency") or "month"
        if frequency not in FREQUENCIES:
            raise FinanceValidationError("计提方式无效。")
        items = content.get("items")
        if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
            raise FinanceValidationError(f"附加税项目应为 1–{MAX_ITEMS} 项。")
        parsed = []
        for index, item in enumerate(items, start=1):
            if not isinstance(item, dict) or set(item) - {"name", "account_code", "rate"}:
                raise FinanceValidationError(f"第 {index} 项附加税无效。")
            name = optional_text(item.get("name"), f"第 {index} 项名称", 32)
            if not name:
                raise FinanceValidationError(f"请填写第 {index} 项附加税名称。")
            parsed.append({"name": name, "account_code": parse_account_code(item.get("account_code")),
                           "rate": _percent(item.get("rate"), f"第 {index} 项比率")})
        return {"frequency": frequency, "base_accounts": _codes(content.get("base_accounts"), "计税基数科目"),
                "expense_account": parse_account_code(content.get("expense_account")), "items": parsed}
    if kind == "income_tax":
        if set(content) - {"method", "fixed_rate", "expense_account", "payable_account", "brackets", "over_ratio", "over_rate"}:
            raise FinanceValidationError("计提所得税选项无效。")
        method = content.get("method") or "small"
        if method not in INCOME_TAX_METHODS:
            raise FinanceValidationError("所得税计提方式无效。")
        brackets = content.get("brackets")
        if not isinstance(brackets, list) or not brackets or len(brackets) > MAX_BRACKETS:
            raise FinanceValidationError(f"小微企业计税标准应为 1–{MAX_BRACKETS} 档。")
        parsed, previous = [], ZERO
        for index, bracket in enumerate(brackets, start=1):
            if not isinstance(bracket, dict) or set(bracket) - {"upto", "ratio", "rate"}:
                raise FinanceValidationError(f"第 {index} 档计税标准无效。")
            upto = _amount_limit(bracket.get("upto"), f"第 {index} 档年应纳税所得额上限")
            if Decimal(upto) <= previous:
                raise FinanceValidationError("各档上限要从小到大。")
            previous = Decimal(upto)
            parsed.append({"upto": upto, "ratio": _percent(bracket.get("ratio"), f"第 {index} 档计税比例"),
                           "rate": _percent(bracket.get("rate"), f"第 {index} 档税率")})
        return {"method": method, "fixed_rate": _percent(content.get("fixed_rate", "25"), "固定税率"),
                "expense_account": parse_account_code(content.get("expense_account")),
                "payable_account": parse_account_code(content.get("payable_account")), "brackets": parsed,
                "over_ratio": _percent(content.get("over_ratio", "100"), "超过上限后的计税比例"),
                "over_rate": _percent(content.get("over_rate", "25"), "超过上限后的税率")}
    raise FinanceValidationError("结转方式无效。")


def tax_accounts(kind: str, content: dict[str, Any]) -> list[tuple[str, str, bool]]:
    """(code, label, must_be_leaf) of every account a tax template uses."""

    if kind == "vat":
        return [(c, "计税收入科目", False) for c in content["income_accounts"]] + [(content["payable_account"], "应交增值税科目", True)]
    if kind == "surtax":
        return ([(c, "计税基数科目", False) for c in content["base_accounts"]] + [(content["expense_account"], "税金及附加科目", True)]
                + [(i["account_code"], f"{i['name']}科目", True) for i in content["items"]])
    return [(content["expense_account"], "所得税费用科目", True), (content["payable_account"], "应交所得税科目", True)]


def is_quarter_end(month: str) -> bool:
    return month[5:] in ("03", "06", "09", "12")


def tax_applicable(kind: str, content: dict[str, Any], month: str) -> bool:
    if kind == "income_tax" or (kind == "surtax" and content.get("frequency") == "quarter"):
        return is_quarter_end(month)
    return True


def _months_of(kind: str, content: dict[str, Any], month: str) -> set[str]:
    if kind == "surtax" and content.get("frequency") == "quarter":
        last = int(month[5:])
        return {f"{month[:4]}-{m:02d}" for m in range(last - 2, last + 1)}
    return {month}


def income_tax_for(profit: Decimal, content: dict[str, Any]) -> Decimal:
    """本年应计所得税 for a year-to-date 利润总额."""

    if profit <= 0:
        return ZERO
    if content["method"] == "fixed":
        return _cent(profit * Decimal(content["fixed_rate"]) / HUNDRED)
    brackets = content["brackets"]
    if profit > Decimal(brackets[-1]["upto"]):
        return _cent(profit * Decimal(content["over_ratio"]) / HUNDRED * Decimal(content["over_rate"]) / HUNDRED)
    tax, lower = ZERO, ZERO
    for bracket in brackets:
        upper = Decimal(bracket["upto"])
        portion = min(profit, upper) - lower
        if portion <= 0:
            break
        tax += portion * Decimal(bracket["ratio"]) / HUNDRED * Decimal(bracket["rate"]) / HUNDRED
        lower = upper
    return _cent(tax)


def should_vat(content: dict[str, Any], base: list[dict[str, Any]], accounts: dict[str, dict[str, Any]],
               leaves: Any) -> dict[Key, Decimal]:
    rate = Decimal(content["rate"])
    wanted = {leaf for code in content["income_accounts"] for leaf in leaves(accounts, code)}
    nets: dict[Key, Decimal] = {}
    for r in base:
        # Closing vouchers (结转损益) empty the income accounts; they are not income.
        if r["account_code"] in wanted and r["bucket"] == "month" and not r["closing"]:
            key = (r["account_code"], r["site_code"], r["business_line"], None)
            normal_credit = accounts[r["account_code"]]["normal_balance"] == "credit"
            nets[key] = nets.get(key, ZERO) + ((r["c"] - r["d"]) if normal_credit else (r["d"] - r["c"]))
    result: dict[Key, Decimal] = {}
    total = ZERO
    for key, net in nets.items():
        tax = _cent(net * rate / (HUNDRED + rate))
        if tax:
            normal_credit = accounts[key[0]]["normal_balance"] == "credit"
            result[key] = tax if normal_credit else -tax  # debit the income account (debit-positive)
            total += tax
    if total:
        payable = (content["payable_account"], None, None, None)
        result[payable] = result.get(payable, ZERO) - total
    return result


def surtax_base(kind: str, content: dict[str, Any], month: str, base: list[dict[str, Any]],
                accounts: dict[str, dict[str, Any]], leaves: Any) -> Decimal:
    wanted = {leaf for code in content["base_accounts"] for leaf in leaves(accounts, code)}
    months = _months_of(kind, content, month)
    return sum((r["c"] for r in base if r["account_code"] in wanted and r["period_month"] in months), ZERO)


def should_surtax(content: dict[str, Any], month: str, base: list[dict[str, Any]], accounts: dict[str, dict[str, Any]],
                  leaves: Any) -> dict[Key, Decimal]:
    if not tax_applicable("surtax", content, month):
        return {}
    amount = surtax_base("surtax", content, month, base, accounts, leaves)
    result: dict[Key, Decimal] = {}
    total = ZERO
    for item in content["items"]:
        tax = _cent(amount * Decimal(item["rate"]) / HUNDRED)
        if tax:
            key = (item["account_code"], None, None, None)
            result[key] = result.get(key, ZERO) - tax
            total += tax
    if total:
        result[(content["expense_account"], None, None, None)] = total
    return result


def should_income_tax(content: dict[str, Any], month: str, base: list[dict[str, Any]], profit_ytd: Decimal,
                      opening_ytd_tax: Decimal) -> dict[Key, Decimal]:
    if not is_quarter_end(month):
        return {}
    accrued = opening_ytd_tax + sum((r["d"] - r["c"] for r in base if r["account_code"] == content["expense_account"]
                                     and r["bucket"] != "old" and not r["closing"]), ZERO)
    amount = _cent(income_tax_for(profit_ytd, content) - accrued)
    if not amount:
        return {}
    return {(content["expense_account"], None, None, None): amount, (content["payable_account"], None, None, None): -amount}
