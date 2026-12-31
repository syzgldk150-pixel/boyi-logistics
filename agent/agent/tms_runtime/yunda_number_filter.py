"""韵达原页的按单号模式。该模式不发送日期条件，故收到完整列表后再按日期取交集。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re

from shared.platform_reports import (
    YUNDA_PROBLEM_PUBLISHED, YUNDA_PROBLEM_QUERY, YUNDA_PROBLEM_RECEIVED, YUNDA_PROBLEM_REPORTED,
)


@dataclass(frozen=True)
class NumberSearch:
    field: str
    result: str
    stamp: str
    limit: int

    def payload(self, number):
        if not isinstance(number, str) or not re.fullmatch("[0-9]{9}|[0-9]{12}", number):
            raise ValueError("请输入完整的韵达主单号。")
        return {self.field: number, "page": 1, "rows": self.limit}

    def select(self, rows, total, number, start, end):
        """Reject ignored filters and partial lists before computing the date intersection."""
        if (not isinstance(rows, list) or type(total) is not int or total != len(rows) or total > self.limit
                or not start or not end or start > end):
            raise ValueError("未取得完整单票列表或查询时间不正确。")
        matched = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or str(row.get(self.result)) != number:
                raise ValueError("返回记录与指定运单不符。")
            stamp = row.get(self.stamp)
            if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}( [0-9]{2}:[0-9]{2}:[0-9]{2})?", stamp):
                raise ValueError("单票记录缺少有效的原站业务日期。")
            datetime.fromisoformat(stamp)
            if self.stamp == "created_time":
                key = row.get("prob_main_id")
                if type(key) not in (int, str) or not str(key).strip() or str(key) in seen:
                    raise ValueError("问题件标识缺失或重复。")
                seen.add(str(key))
            if start <= stamp[:10] <= end:
                matched.append(row)
        return matched


def intersect_problems(matches, number, directed, total, limit):
    """The waybill list ignores the direction. Require the same ticket identities on both original lists."""
    if not isinstance(directed, list) or type(total) is not int or total != len(directed) or total > limit:
        raise ValueError("未取得完整的指定方向问题件列表。")
    accepted = {}
    for row in directed:
        if (not isinstance(row, dict) or type(row.get("prob_main_id")) not in (str, int)
                or not row["prob_main_id"] or not str(row["prob_main_id"]).strip()
                or str(row["prob_main_id"]) in accepted or not row.get("ship_no")):
            raise ValueError("原站问题件或运单标识缺失或重复。")
        accepted[str(row["prob_main_id"])] = row
    selected = []
    for row in matches:
        target = accepted.get(str(row["prob_main_id"]))
        if target is not None:
            if str(target["ship_no"]) != number or target.get("created_time") != row["created_time"]:
                raise ValueError("单票和指定方向查询的问题件不一致。")
            selected.append(row)
    if len(selected) != sum(str(item["ship_no"]) == number for item in directed):
        raise ValueError("两次读取的指定运单记录不一致。")
    return selected


PUBLISHED = NumberSearch("shipNo[]", "ship_no", "created_time", 200)
PROBLEMS = NumberSearch("LogisticsId[]", "ship_no", "created_time", 200)
REPORTS = {
    YUNDA_PROBLEM_PUBLISHED: PUBLISHED,
    YUNDA_PROBLEM_QUERY: PROBLEMS,
    YUNDA_PROBLEM_RECEIVED: PROBLEMS,
    YUNDA_PROBLEM_REPORTED: PROBLEMS,
    "寄件运单管理": NumberSearch("LogisticsId[]", "Logistics_Id", "Mail_Date", 20),
    "派件运单管理": NumberSearch("LogisticsId[]", "Logistics_Id", "Sign_Time", 20),
}
