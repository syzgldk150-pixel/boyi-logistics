"""“每隔 N 分钟”定时（2026-12-03，自动接单插件拆分时加入）。

项目定时 DTO 仍是闭合的 ``{kind, times, enabled}``：``kind="interval"`` 时 ``times`` 只有一项，
是间隔分钟数的字符串（例如 ``["5"]``），落成一行 cron ``*/5 * * * *``。

只有在 manifest 的定时入口上写了 ``schedule.expression = "*/N * * * *"`` 的插件才开放这种定时
（``service_v2_contract.py`` 据此给出 ``allowed_kinds``），其他已安装插件的签名定时能力不变。
可选运行时段（2026-12-03 用户：“每天 8 点-20 点每隔 5 分钟”）：``times`` 为
``[分钟数, "HH:00", "HH:00"]``，起止都是整点、起点早于终点，两端都运行；落成两行 cron，
例如 8 点到 20 点每 5 分钟为 ``*/5 8-19 * * *`` 与 ``0 20 * * *``。只有一项分钟数时为全天。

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


_HOUR = re.compile(r"^(?:[01]\d|2[0-3]):00$")
_WINDOW_MAIN = re.compile(r"^\*/(\d{1,2}) (\d{1,2})(?:-(\d{1,2}))? \* \* \*$")
_WINDOW_END = re.compile(r"^0 (\d{1,2}) \* \* \*$")


def interval_times_valid(times: Any) -> bool:
    if not isinstance(times, (list, tuple)) or len(times) not in (1, 3):
        return False
    if any(not isinstance(item, str) for item in times) or times[0] not in INTERVAL_MINUTES:
        return False
    if len(times) == 1:
        return True
    start, end = times[1], times[2]
    return bool(_HOUR.fullmatch(start) and _HOUR.fullmatch(end) and start < end)


def interval_expressions(times: Any) -> tuple[str, ...]:
    """The cron rows for a valid interval DTO ``times``."""

    if not interval_times_valid(times):
        raise ValueError("interval schedule is not supported")
    minutes = times[0]
    if len(times) == 1:
        return (interval_expression(minutes),)
    start, end = int(times[1][:2]), int(times[2][:2])
    hours = f"{start}" if end - start == 1 else f"{start}-{end - 1}"
    return (f"*/{minutes} {hours} * * *", f"0 {end} * * *")


def interval_times_from_expressions(expressions: Any) -> list[str] | None:
    """The interval DTO ``times`` for exactly these cron rows, else None."""

    rows = [str(item or "").strip() for item in expressions or ()]
    if len(rows) == 1:
        minutes = interval_from_expression(rows[0])
        return [minutes] if minutes is not None else None
    if len(rows) != 2:
        return None
    for main, tail in (rows, rows[::-1]):
        main_match = _WINDOW_MAIN.fullmatch(main)
        tail_match = _WINDOW_END.fullmatch(tail)
        if main_match is None or tail_match is None:
            continue
        minutes, start, last = main_match.group(1), int(main_match.group(2)), main_match.group(3)
        last_hour = int(last) if last is not None else start
        end = int(tail_match.group(1))
        times = [minutes, f"{start:02d}:00", f"{end:02d}:00"]
        if end == last_hour + 1 and last_hour >= start and interval_times_valid(times):
            return times
    return None


def manifest_declares_interval(scheduler_items: Any) -> bool:
    """A scheduler contribution whose schedule is an exact supported interval cron."""

    for item in scheduler_items or ():
        schedule = item.get("schedule") if isinstance(item, Mapping) else None
        if isinstance(schedule, Mapping) and interval_from_expression(schedule.get("expression")) is not None:
            return True
    return False


__all__ = ["INTERVAL_KIND", "INTERVAL_MINUTES", "interval_expression", "interval_expressions",
           "interval_from_expression", "interval_times_from_expressions", "interval_times_valid",
           "manifest_declares_interval"]
