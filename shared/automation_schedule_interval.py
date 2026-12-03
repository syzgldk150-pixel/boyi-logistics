"""“每隔 N 分钟”定时（2026-12-03，自动接单插件拆分时加入）。

项目定时 DTO 仍是闭合的 ``{kind, times, enabled}``：``kind="interval"`` 时 ``times`` 只有一项，
是间隔分钟数的字符串（例如 ``["5"]``），落成一行 cron ``*/5 * * * *``。

只有在 manifest 的定时入口上写了 ``schedule.expression = "*/N * * * *"`` 的插件才开放这种定时
（``service_v2_contract.py`` 据此给出 ``allowed_kinds``），其他已安装插件的签名定时能力不变。
15 分钟不在可选项里：``*/15 * * * *`` 是历史上“每天 96 个时间点”的专用写法，避免两种读法。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

INTERVAL_KIND = "interval"
INTERVAL_MINUTES: tuple[str, ...] = ("5", "10", "20", "30")
_EXPRESSION = re.compile(r"^\*/(\d{1,2}) \* \* \* \*$")


def interval_expression(minutes: str) -> str:
    if minutes not in INTERVAL_MINUTES:
        raise ValueError("interval minutes are not supported")
    return f"*/{minutes} * * * *"


def interval_from_expression(expression: Any) -> str | None:
    """The interval minutes for one exact supported cron row, else None."""

    match = _EXPRESSION.fullmatch(str(expression or "").strip())
    if match is None or match.group(1) not in INTERVAL_MINUTES:
        return None
    return match.group(1)


def interval_times_valid(times: Any) -> bool:
    return (isinstance(times, (list, tuple)) and len(times) == 1
            and isinstance(times[0], str) and times[0] in INTERVAL_MINUTES)


def manifest_declares_interval(scheduler_items: Any) -> bool:
    """A scheduler contribution whose schedule is an exact supported interval cron."""

    for item in scheduler_items or ():
        schedule = item.get("schedule") if isinstance(item, Mapping) else None
        if isinstance(schedule, Mapping) and interval_from_expression(schedule.get("expression")) is not None:
            return True
    return False


__all__ = ["INTERVAL_KIND", "INTERVAL_MINUTES", "interval_expression", "interval_from_expression",
           "interval_times_valid", "manifest_declares_interval"]
