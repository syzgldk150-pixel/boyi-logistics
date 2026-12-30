"""Platform and business-day phrases shared by the Console read shortcuts."""
from __future__ import annotations

from datetime import date, timedelta
import re

from agent.boyi_mcp import ToolProblem

PLATFORMS_BY_NAME = {"百世快运": "best", "百世": "best", "韵达": "yunda", "融辉": "ronghui"}
ACCOUNTS_BY_NAME = {"邵阳大祥S站": "ronghui_daxiang_s", "大祥S站": "ronghui_daxiang_s", "大祥S": "ronghui_daxiang_s",
             "邵阳大祥站": "price_default", "大祥站": "price_default", "大祥": "price_default",
             "邵阳自提部": "ronghui_self_pickup_problem", "自提部": "ronghui_self_pickup_problem"}
_DATES = re.compile(r"(\d{4}-\d\d-\d\d)(?:[至到~～](\d{4}-\d\d-\d\d))?|今天|今日|昨天|昨日|前天|本月|最近[七7]天|近[七7]天")


def period_args(compact: str, today: date):
    periods = list(_DATES.finditer(compact))
    if len(periods) > 1:
        raise ToolProblem("请指定一个日期或连续日期范围。")
    args = {}
    if periods:
        period = periods[0]
        text = period.group(0)
        compact = compact[:period.start()] + compact[period.end():]
        if period[1]:
            args.update(date_from=period[1], date_to=period[2] or period[1])
        else:
            end = today - timedelta(days={"前天": 2, "昨天": 1, "昨日": 1}.get(text, 0))
            first = end.replace(day=1) if text == "本月" else end - timedelta(days=6 if "近" in text else 0)
            args.update(date_from=first.isoformat(), date_to=end.isoformat())
    return compact, args
