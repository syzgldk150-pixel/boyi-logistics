"""固定资产折旧计算（财务第④期，2026-12-10 用户定，按《小企业会计准则》）.

纯计算，不读库。规则：

- 开始使用当月不提，下月起提（``dep_start``）；清理当月照提，之后不提；录入月之前不在账上。
- 年限平均法：月折旧 = (原值 − 残值) ÷ 月数，四舍五入到分，每月相同、最后一月补尾差；漏提、改过原值或年限、
  期初累计折旧与计划不同时，把（净值 − 残值）按剩余月数重新平均。
- 双倍余额递减法：年折旧率 = 2 ÷ 年限，按每个折旧年度开始时的净值算出年额、平均到 12 个月；
  最后两年改为把（净值 − 残值）在剩余月数里平均（同上）。录入前的年度开始净值按原值理论推算。
- 不提折旧：一直为 0。提足（净值到残值或月数用完）不再提；提前报废不补提；不做减值。

``records`` 是这张卡片已生成（凭证有效）的各月计提，``{月份: 金额}``，只含录入月及以后。
"""

from __future__ import annotations

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

ZERO = Decimal("0")
CENT = Decimal("0.01")
HUNDRED = Decimal("100")
METHODS = {"straight_line": "年限平均法", "double_declining": "双倍余额递减法", "none": "不提折旧"}


def cent(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def month_index(month: str) -> int:
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def month_text(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def add_months(month: str, count: int) -> str:
    return month_text(month_index(month) + count)


def months_between(start: str, end: str) -> int:
    """``end`` − ``start`` in months (negative when ``end`` is earlier)."""

    return month_index(end) - month_index(start)


def dep_start(start_date: dt.date) -> str:
    """当月增加下月起提：the first month that is depreciated."""

    return month_text(start_date.year * 12 + start_date.month)


def residual_value(original: Decimal, rate: Decimal) -> Decimal:
    return cent(original * rate / HUNDRED)


def is_original_card(asset: dict[str, Any]) -> bool:
    """开始使用月早于录入月：原始卡片（期初累计折旧手填，不生成购入凭证）."""

    return f"{asset['start_date'].year:04d}-{asset['start_date'].month:02d}" < asset["entry_month"]


def _theoretical_ddb_accumulated(original: Decimal, months: int, elapsed: int) -> Decimal:
    """Accumulated depreciation after ``elapsed`` whole years of pure 双倍余额递减 (no residual yet)."""

    years = Decimal(months) / 12
    accumulated = ZERO
    for _ in range(elapsed // 12):
        accumulated += cent((original - accumulated) * 2 / years / 12) * 12
    return accumulated


def theoretical_accumulated(asset: dict[str, Any], through_months: int) -> Decimal:
    """A reference for 期初累计折旧: the schedule's accumulated after ``through_months`` depreciated months."""

    records: dict[str, Decimal] = {}
    first = dep_start(asset["start_date"])
    probe = {**asset, "entry_month": first, "opening_accumulated": ZERO, "status": "in_use", "disposed_month": None}
    total = ZERO
    for offset in range(max(0, min(through_months, int(asset["months"])))):
        month = add_months(first, offset)
        amount = month_amount(probe, month, records)
        records[month] = amount
        total += amount
    return total


def accumulated_before(asset: dict[str, Any], month: str, records: dict[str, Decimal]) -> Decimal:
    return Decimal(asset["opening_accumulated"]) + sum((v for m, v in records.items() if m < month), ZERO)


def accumulated_through(asset: dict[str, Any], month: str, records: dict[str, Decimal]) -> Decimal:
    return Decimal(asset["opening_accumulated"]) + sum((v for m, v in records.items() if m <= month), ZERO)


def in_books(asset: dict[str, Any], month: str) -> bool:
    """The card is on the books in ``month``: entered by then and not disposed before it."""

    if month < asset["entry_month"]:
        return False
    return not (asset["status"] == "disposed" and asset["disposed_month"] and month > asset["disposed_month"])


def month_amount(asset: dict[str, Any], month: str, records: dict[str, Decimal]) -> Decimal:
    """本月应提折旧 for one card, from its current values and the depreciation already generated before ``month``."""

    if asset["method"] == "none" or not in_books(asset, month):
        return ZERO
    first = dep_start(asset["start_date"])
    if month < first:
        return ZERO
    total = int(asset["months"])
    elapsed = months_between(first, month)
    if elapsed >= total:
        return ZERO
    remaining = total - elapsed
    original = Decimal(asset["original_value"])
    room = original - accumulated_before(asset, month, records) - residual_value(original, Decimal(asset["residual_rate"]))
    if room <= 0:
        return ZERO
    residual = residual_value(original, Decimal(asset["residual_rate"]))
    if asset["method"] == "double_declining" and remaining > 24:
        year_start = add_months(first, elapsed - elapsed % 12)
        amount = cent(_accumulated_base(asset, year_start, elapsed - elapsed % 12, records) * 2 / (Decimal(total) / 12) / 12)
    elif asset["method"] == "double_declining" and total > 24:
        switch = add_months(first, total - 24)
        amount = _straight(room, remaining, _accumulated_base(asset, switch, total - 24, records) - residual, 24)
    else:
        amount = _straight(room, remaining, original - residual, total)
    return max(ZERO, min(amount, room))


def _accumulated_base(asset: dict[str, Any], month: str, elapsed: int, records: dict[str, Decimal]) -> Decimal:
    """Net value at the start of ``month`` (before the card was entered: the pure 双倍余额递减 schedule)."""

    original = Decimal(asset["original_value"])
    if month >= asset["entry_month"]:
        return original - accumulated_before(asset, month, records)
    return original - _theoretical_ddb_accumulated(original, int(asset["months"]), elapsed)


def _straight(room: Decimal, remaining: int, base: Decimal, span: int) -> Decimal:
    """平均摊：在计划上（已提正好是每月定额 × 已过月数）时每月同额、最后一月补尾差；不在计划上（漏提、改过原值或年限、
    期初手填不同）时把剩余可提额按剩余月数重新平均。"""

    if remaining == 1:
        return room
    monthly = cent(base / span)
    if room - monthly * remaining == base - monthly * span:
        return monthly
    return cent(room / remaining)
