"""工资计算（财务第⑤期，2026-12-10 用户对照好会计定），纯函数，全部 Decimal、分位四舍五入.

- 应发 = Σ税前加项 − Σ税前减项。
- 社保公积金：每项 = 基数 × 比例（公司、个人分别算）；基数先取员工自己的（社保、公积金分开），没有取统一设置；
  比例为空的部分不算；工伤、生育只有公司部分；员工“不缴社保公积金”时全部为 0。
- 个税按居民个人工资薪金累计预扣法：本年累计应发 − 5000×本年在本单位领薪月数 − 累计个人社保公积金 − 累计专项附加扣除
  = 累计应纳税所得额，按年度七级税率表求累计应纳税额，减本年已预扣（以前月份的最终个税）= 本期应扣；负数记 0（不退）。
- 实发 = 应发 − 个人社保公积金 − 个税 − Σ税后减项。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

ZERO = Decimal("0")
CENT = Decimal("0.01")
HUNDRED = Decimal("100")
MONTHLY_DEDUCTION = Decimal("5000")
# 居民个人工资薪金所得预扣率表（年度累计）：上限、税率%、速算扣除数。
TAX_BRACKETS = (
    (Decimal("36000"), Decimal("3"), Decimal("0")),
    (Decimal("144000"), Decimal("10"), Decimal("2520")),
    (Decimal("300000"), Decimal("20"), Decimal("16920")),
    (Decimal("420000"), Decimal("25"), Decimal("31920")),
    (Decimal("660000"), Decimal("30"), Decimal("52920")),
    (Decimal("960000"), Decimal("35"), Decimal("85920")),
    (None, Decimal("45"), Decimal("181920")),
)
ITEM_KINDS = {"add": "税前加项", "deduct": "税前减项", "after_tax": "税后减项"}


def cent(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def text(value: Decimal) -> str:
    return format(cent(value), "f")


def tax_rate(taxable: Decimal) -> tuple[Decimal, Decimal]:
    for upper, rate, quick in TAX_BRACKETS:
        if upper is None or taxable <= upper:
            return rate, quick
    raise AssertionError("unreachable")


def social_amounts(items: list[dict[str, Any]], employee: dict[str, Any]) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """``({code: personal}, {code: company})`` for one employee; only items with a base and a rate count."""

    personal: dict[str, Decimal] = {}
    company: dict[str, Decimal] = {}
    if not employee["social_enabled"]:
        return personal, company
    for item in items:
        if not item["is_active"]:
            continue
        own = employee["fund_base"] if item["is_fund"] else employee["social_base"]
        base = own if own is not None else item["base"]
        if base is None:
            continue
        if item["company_rate"] is not None:
            company[item["code"]] = cent(base * item["company_rate"] / HUNDRED)
        if item["has_personal"] and item["personal_rate"] is not None:
            personal[item["code"]] = cent(base * item["personal_rate"] / HUNDRED)
    return personal, company


def cumulative_tax(*, gross: Decimal, personal: Decimal, special: Decimal, prior: dict[str, Decimal]) -> dict[str, Any]:
    """本期应扣个税参考值与计算过程；``prior`` 为本年以前月份（含启用前累计）的 income/months/social/special/tax."""

    months = int(prior["months"]) + 1
    income = prior["income"] + gross
    deduction = MONTHLY_DEDUCTION * months
    social = prior["social"] + personal
    special_total = prior["special"] + special
    taxable = max(income - deduction - social - special_total, ZERO)
    rate, quick = tax_rate(taxable)
    payable = max(cent(taxable * rate / HUNDRED - quick), ZERO)
    current = max(payable - prior["tax"], ZERO)
    return {
        "tax": current,
        "detail": {"months": months, "income": text(income), "deduction": text(deduction), "social": text(social),
                   "special": text(special_total), "taxable": text(taxable), "rate": format(rate, "f"), "quick": text(quick),
                   "payable": text(payable), "withheld": text(prior["tax"]), "current": text(current)},
    }


def compute_line(*, items: list[dict[str, Any]], amounts: dict[int, Decimal], social_items: list[dict[str, Any]],
                 employee: dict[str, Any], special: Decimal, prior: dict[str, Decimal], tax_final: Decimal | None) -> dict[str, Any]:
    """One employee's line of the sheet; ``tax_final`` None uses the reference value."""

    add = sum((amounts.get(i["id"], ZERO) for i in items if i["kind"] == "add"), ZERO)
    deduct = sum((amounts.get(i["id"], ZERO) for i in items if i["kind"] == "deduct"), ZERO)
    after_tax = sum((amounts.get(i["id"], ZERO) for i in items if i["kind"] == "after_tax"), ZERO)
    gross = cent(add - deduct)
    personal, company = social_amounts(social_items, employee)
    personal_total = sum(personal.values(), ZERO)
    fund_codes = {i["code"] for i in social_items if i["is_fund"]}
    company_fund = sum((v for k, v in company.items() if k in fund_codes), ZERO)
    company_social = sum((v for k, v in company.items() if k not in fund_codes), ZERO)
    tax = cumulative_tax(gross=gross, personal=personal_total, special=special, prior=prior)
    final = tax["tax"] if tax_final is None else tax_final
    net = cent(gross - personal_total - final - after_tax)
    return {"gross": gross, "personal": personal, "company": company, "personal_total": personal_total,
            "company_social": company_social, "company_fund": company_fund, "tax_reference": tax["tax"], "tax_detail": tax["detail"],
            "tax_final": final, "tax_overridden": tax_final is not None and tax_final != tax["tax"], "after_tax": cent(after_tax),
            "net": net}
