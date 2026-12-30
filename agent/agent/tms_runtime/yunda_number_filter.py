"""韵达原页的按单号模式。该模式不发送日期条件，故收到完整列表后再按日期取交集。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re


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


PUBLISHED = NumberSearch("shipNo[]", "ship_no", "created_time", 200)
PROBLEMS = NumberSearch("LogisticsId[]", "ship_no", "created_time", 200)
REPORTS = {
    "问题件发布": PUBLISHED,
    "问题件查询": PROBLEMS,
    "寄件运单管理": NumberSearch("LogisticsId[]", "Logistics_Id", "Mail_Date", 20),
    "派件运单管理": NumberSearch("LogisticsId[]", "Logistics_Id", "Sign_Time", 20),
}
