"""固定资产折旧计算（财务第④期）：年限平均、双倍余额递减、不提折旧与起止月份。"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from shared.finance.assets.calc import add_months, dep_start, month_amount, theoretical_accumulated


def card(**fields):
    base = {"start_date": dt.date(2026, 10, 10), "entry_month": "2026-10", "method": "straight_line", "original_value": Decimal("120000"),
            "months": 36, "residual_rate": Decimal("5"), "opening_accumulated": Decimal("0"), "status": "in_use", "disposed_month": None}
    base.update(fields)
    return base


def schedule(asset, months):
    records = {}
    month = dep_start(asset["start_date"])
    for _ in range(months):
        records[month] = month_amount(asset, month, records)
        month = add_months(month, 1)
    return records


def test_straight_line_starts_next_month_and_last_month_takes_the_remainder():
    asset = card()
    assert month_amount(asset, "2026-10", {}) == 0  # 当月增加当月不提
    records = schedule(asset, 40)
    amounts = list(records.values())
    assert amounts[0] == Decimal("3166.67") and amounts[34] == Decimal("3166.67")
    assert amounts[35] == Decimal("3166.55")  # 114000 − 35 × 3166.67
    assert sum(amounts) == Decimal("114000.00") and amounts[36:] == [0, 0, 0, 0]  # 提足不再提


def test_skipped_month_is_caught_up_over_the_remaining_months():
    asset = card(original_value=Decimal("36000"))
    records = {"2026-11": Decimal("950.00")}
    # 12 月没生成：1 月按剩余 34 个月摊 (34200 − 950) / 34
    assert month_amount(asset, "2027-01", records) == Decimal("977.94")


def test_double_declining_uses_year_start_net_value_then_straight_line_for_last_two_years():
    asset = card(method="double_declining", original_value=Decimal("100000"), months=60)
    records = schedule(asset, 60)
    values = list(records.values())
    assert values[0] == Decimal("3333.33") and values[11] == Decimal("3333.33")  # 100000 × 40% / 12
    assert values[12] == Decimal("2000.00")  # (100000 − 40000) × 40% / 12
    assert values[24] == Decimal("1200.00")  # 第三年 36000 × 40% / 12
    tail = values[36:]
    assert len(set(tail[:-1])) == 1  # 最后两年平均
    assert sum(values) == Decimal("95000.00")


def test_none_method_disposal_and_entry_month_bounds():
    assert month_amount(card(method="none"), "2026-12", {}) == 0
    disposed = card(status="disposed", disposed_month="2026-12")
    assert month_amount(disposed, "2026-12", {"2026-11": Decimal("3166.67")}) == Decimal("3166.67")  # 当月减少当月照提
    assert month_amount(disposed, "2027-01", {}) == 0
    opening = card(start_date=dt.date(2024, 1, 5), entry_month="2026-10", opening_accumulated=Decimal("101333.44"))
    assert month_amount(opening, "2026-09", {}) == 0  # 录入之前不在账上
    assert month_amount(opening, "2026-10", {}) == Decimal("3166.67")  # 期初正好 32 个月：照常每月定额
    off = card(start_date=dt.date(2024, 1, 5), entry_month="2026-10", opening_accumulated=Decimal("100000"))
    assert month_amount(off, "2026-10", {}) == Decimal("3500.00")  # 期初与计划不同：(120000 − 100000 − 6000) / 4


def test_theoretical_accumulated_is_the_opening_reference():
    assert theoretical_accumulated(card(original_value=Decimal("36000")), 3) == Decimal("2850.00")
