"""首页消息中心的显示时间范围（用户确认 2026-11-18）。

常规待办显示最近 3 天内有动态的未完成记录，问题件另保留近 30 天内待我方回复的记录。
动态时间取登记/发布、催单、回复、处理等原系统时间中最新的一个。
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Iterable, Mapping

from shared.customer_problem_policy import OPEN_WINDOW_DAYS
from shared.customer_service_ai import problem_needs_reply

RECENT_DAYS = 3
PROBLEM_NOTE = f"显示最近{RECENT_DAYS}天的问题件，并保留近{OPEN_WINDOW_DAYS}天收到且仍待我方回复的问题件。"
RECENT_NOTE = "只显示最近3天（今天、昨天、前天）有新登记、催单、回复或处理的未完成记录。"


def today() -> dt.date:
    """Single clock for the window; tests replace this function."""
    return dt.date.today()


def cutoff_date(current: dt.date | None = None) -> dt.date:
    return (current or today()) - dt.timedelta(days=RECENT_DAYS - 1)


def _date(value: Any) -> dt.date | None:
    text = str(value or "").strip()[:10]
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        return None


def problem_cutoff_date(end: dt.date) -> dt.date:
    return end - dt.timedelta(days=OPEN_WINDOW_DAYS - 1)


def include_published_problem(row: Mapping[str, Any], end: dt.date) -> bool:
    """扩大登记/发布时间查询后，较早的记录只保留待我方回复的。无可读时间沿用原显示规则。"""
    published = _date(row.get("registered_at")) or _date(row.get("registration_saved_at"))
    if published is None:
        return True
    return problem_cutoff_date(end) <= published <= end and (published >= cutoff_date(end) or problem_needs_reply(row))


def latest_activity(values: Iterable[Any]) -> str:
    """Return the latest parseable original timestamp text, or an empty string."""
    dated = [str(value).strip() for value in values if _date(value) is not None]
    return max(dated) if dated else ""


def is_recent(values: Iterable[Any]) -> bool:
    """A record without any readable time stays visible: it cannot be proven stale."""
    dates = [day for day in (_date(value) for value in values) if day is not None]
    return not dates or max(dates) >= cutoff_date()


# 投诉/仲裁完整列表（用户 2026-12-02）：与消息中心同一读取，只把“最近 3 天、未完结”换成所选日期、状态和单号。
CASE_QUERY_MAX_DAYS = 31  # 融辉投诉与韵达仲裁原页一次最多查 31 天


class CaseQuery:
    """一次列表查询的条件；``CaseQuery.recent()`` 就是消息中心的口径。"""

    __slots__ = ("start", "end", "keyword", "open_only")

    def __init__(self, start: dt.date, end: dt.date, *, keyword: str = "", open_only: bool = True) -> None:
        if end < start:
            raise ValueError("结束日期不能早于开始日期。")
        if (end - start).days + 1 > CASE_QUERY_MAX_DAYS:
            raise ValueError(f"一次最多查询 {CASE_QUERY_MAX_DAYS} 天。")
        self.start, self.end = start, end
        self.keyword = str(keyword or "").strip()
        self.open_only = bool(open_only)

    @classmethod
    def recent(cls) -> "CaseQuery":
        end = today()
        return cls(cutoff_date(end), end)

    def in_range(self, values: Iterable[Any]) -> bool:
        """任一原系统时间落在所选日期内；没有可读时间的记录不能证明过期，照常显示。"""
        dates = [day for day in (_date(value) for value in values) if day is not None]
        return not dates or any(self.start <= day <= self.end for day in dates)

    def matches(self, *texts: Any) -> bool:
        """单号或正文包含关键词（不区分大小写）；没填关键词时都算。"""
        if not self.keyword:
            return True
        needle = self.keyword.lower()
        return any(needle in str(text or "").lower() for text in texts)
