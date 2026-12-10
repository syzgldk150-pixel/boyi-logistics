"""工资计算（财务第⑤期）：社保公积金、累计预扣法个税、实发."""
from __future__ import annotations

from decimal import Decimal

from shared.finance.payroll.calc import compute_line, cumulative_tax, social_amounts, tax_rate

D = Decimal
ZERO_PRIOR = {"income": D("0"), "months": D("0"), "social": D("0"), "special": D("0"), "tax": D("0")}
ITEMS = [{"id": 1, "kind": "add"}, {"id": 2, "kind": "add"}, {"id": 3, "kind": "deduct"}, {"id": 4, "kind": "after_tax"}]


def social(code, *, base=None, company=None, personal=None, fund=False, has_personal=True, active=True):
    return {"code": code, "is_fund": fund, "has_personal": has_personal, "base": base, "company_rate": company,
            "personal_rate": personal, "is_active": active}


def employee(**overrides):
    return {"social_enabled": True, "social_base": None, "fund_base": None, **overrides}


def test_tax_brackets_edges():
    assert tax_rate(D("36000")) == (D("3"), D("0"))
    assert tax_rate(D("36000.01")) == (D("10"), D("2520"))
    assert tax_rate(D("960000.01")) == (D("45"), D("181920"))


def test_social_uses_own_base_and_skips_missing_rates():
    items = [social("pension", base=D("4000"), company=D("16"), personal=D("8")),
             social("injury", base=D("4000"), company=D("0.4"), has_personal=False),
             social("medical", base=D("4000")),  # 比例留空：不计算
             social("housing_fund", base=D("3000"), company=D("5"), personal=D("5"), fund=True)]
    personal, company = social_amounts(items, employee(social_base=D("5000")))
    assert personal == {"pension": D("400.00"), "housing_fund": D("150.00")}
    assert company == {"pension": D("800.00"), "injury": D("20.00"), "housing_fund": D("150.00")}
    assert social_amounts(items, employee(social_enabled=False)) == ({}, {})


def test_cumulative_withholding_two_months():
    # 1 月：应发 10000，个人社保 1000，专项 1000 → 应纳税所得 3000，税 90
    first = cumulative_tax(gross=D("10000"), personal=D("1000"), special=D("1000"), prior=ZERO_PRIOR)
    assert first["tax"] == D("90.00")
    # 2 月：累计 20000−10000−2000−2000=6000 → 180，已扣 90 → 90
    prior = {"income": D("10000"), "months": D("1"), "social": D("1000"), "special": D("1000"), "tax": D("90")}
    second = cumulative_tax(gross=D("10000"), personal=D("1000"), special=D("1000"), prior=prior)
    assert second["tax"] == D("90.00")
    assert second["detail"]["months"] == 2 and second["detail"]["taxable"] == "6000.00"


def test_cumulative_crosses_bracket_and_never_negative():
    prior = {"income": D("40000"), "months": D("1"), "social": D("0"), "special": D("0"), "tax": D("1050")}
    # 累计 80000−10000=70000 → 70000×10%−2520=4480，已扣 1050 → 3430
    assert cumulative_tax(gross=D("40000"), personal=D("0"), special=D("0"), prior=prior)["tax"] == D("3430.00")
    low = cumulative_tax(gross=D("3000"), personal=D("0"), special=D("0"), prior={**prior, "income": D("0"), "tax": D("500")})
    assert low["tax"] == D("0")


def test_compute_line_net_and_override():
    items = [social("pension", base=D("5000"), company=D("16"), personal=D("8")),
             social("housing_fund", base=D("5000"), company=D("5"), personal=D("5"), fund=True)]
    amounts = {1: D("8000"), 2: D("500"), 3: D("100"), 4: D("50")}
    line = compute_line(items=ITEMS, amounts=amounts, social_items=items, employee=employee(), special=D("0"), prior=ZERO_PRIOR,
                        tax_final=None)
    assert line["gross"] == D("8400.00")
    assert line["personal_total"] == D("650.00")
    assert line["company_social"] == D("800.00") and line["company_fund"] == D("250.00")
    # 8400−5000−650=2750 → 82.50
    assert line["tax_reference"] == D("82.50") and line["tax_final"] == D("82.50") and not line["tax_overridden"]
    assert line["net"] == D("8400") - D("650") - D("82.50") - D("50")
    changed = compute_line(items=ITEMS, amounts=amounts, social_items=items, employee=employee(), special=D("0"), prior=ZERO_PRIOR,
                           tax_final=D("80"))
    assert changed["tax_final"] == D("80") and changed["tax_overridden"] and changed["tax_reference"] == D("82.50")
