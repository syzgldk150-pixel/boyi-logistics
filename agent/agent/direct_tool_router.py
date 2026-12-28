"""确定性文本指令路由：价格、打卡、统计等。"""

from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from types import MappingProxyType
from typing import Any

from agent.business_query import AutomationOperationsQueryService, BusinessQueryError
from agent.feishu_command_contract import is_unconditional_host_feishu_command_text
from agent.tracking_number_validation import validate_tracking_number
from agent.transport_intents import parse_transport_intent
from agent.transport_shortcuts import parse_transport_shortcut

PRICE_PREFIX_RE = re.compile(r"^\s*(?:三平台报价|报价|价格)(?:查询)?\s*[:：]?\s*(.+?)\s*$", re.IGNORECASE)
QUOTE_PLUGIN_COMMAND = "三平台报价"
PRICE_SPLIT_RE = re.compile(r"[，,；;]")
TRACKING_QUERY_RE = re.compile(
    r"^\s*(?P<prefix>查(?:单号|运单|物流|快递)|单号查询|运单查询|物流查询|韵达|融辉|查?百世(?:快运)?(?:单号|运单|物流)?)"
    r"\s*[:：]?\s*(?P<code>[A-Za-z0-9]+)\s*$",
    re.IGNORECASE,
)
BARE_TRACKING_RE = re.compile(
    r"^\s*(?P<code>RC[A-Za-z0-9]+|R\d[A-Za-z0-9]*|200\d+|000\d+|\d{9,})\s*$",
    re.IGNORECASE,
)

DEPRECATED_SPLIT_COMMAND_RE = re.compile(
    r"^\s*(?:分批问题件|(?:上报|投诉)?分批差错(?:上报)?|上传分批/未到问题件)\s*$",
    re.IGNORECASE,
)

SELF_PICKUP_PROBLEM_UPLOAD_RE = re.compile(
    r"^(?=.*(?:自提(?:部)?|大祥S站|大祥S站自提))(?=.*问题件)(?=.*(?:到货|上传)).*$|^(?=.*开单为自提件)(?=.*问题件).*$",
    re.IGNORECASE,
)
SELF_PICKUP_PROBLEM_LABEL = "自提到货问题件"

SPLIT_PENDING_PROBLEM_UPLOAD_RE = re.compile(
    r"^\s*分批\s*$",
    re.IGNORECASE,
)
SPLIT_PENDING_PROBLEM_LABEL = "分批问题件"

@dataclass(frozen=True)
class FeishuCommandRegistration:
    """One code-owned fixed-command family bound to one signed project route."""

    command_id: str
    route_key: str
    trigger_tool_names: tuple[str, ...]


# Fixed phrases remain code-owned. Installed projects only own the signed route
# resource resolved by the Feishu adapter; installing a plugin must never make
# arbitrary text executable. Preview/formal tools intentionally share one route.
FEISHU_COMMAND_REGISTRATIONS = (
    FeishuCommandRegistration("scan_codes", "builtin.scan_codes", ("sync_scan_codes",)),
    FeishuCommandRegistration("arrive_list", "builtin.arrive_list", ("sync_arrive_list",)),
    FeishuCommandRegistration(
        "send_order",
        "builtin.send_order",
        ("sync_daily_send_orders",),
    ),
    FeishuCommandRegistration(
        "yunda_send_waybills",
        "builtin.yunda_send_waybills",
        ("sync_yunda_send_waybills",),
    ),
    FeishuCommandRegistration(
        "yunda_dispatch_forecast",
        "builtin.yunda_dispatch_forecast",
        ("sync_yunda_dispatch_forecast",),
    ),
    FeishuCommandRegistration(
        "arrival_stats",
        "builtin.arrival_stats",
        ("sync_arrival_stats",),
    ),
    FeishuCommandRegistration(
        "self_pickup_problem_upload",
        "builtin.self_pickup_problem_upload",
        ("preview_self_pickup_problems", "self_pickup_problem_upload"),
    ),
    FeishuCommandRegistration(
        "split_pending_problem_upload",
        "builtin.split_pending_problem_upload",
        ("preview_split_pending_problems", "split_pending_problem_upload"),
    ),
)


def _validate_feishu_command_registrations(
    registrations: tuple[FeishuCommandRegistration, ...],
) -> dict[str, str]:
    command_ids: set[str] = set()
    route_keys: set[str] = set()
    tool_routes: dict[str, str] = {}
    for registration in registrations:
        command_id = str(registration.command_id or "").strip()
        route_key = str(registration.route_key or "").strip()
        tools = tuple(str(item or "").strip() for item in registration.trigger_tool_names)
        if not command_id or command_id in command_ids:
            raise RuntimeError("Feishu fixed-command ids must be non-empty and unique")
        if not route_key or route_key in route_keys:
            raise RuntimeError("Feishu fixed-command routes must be non-empty and unique")
        if not tools or not all(tools) or len(tools) != len(set(tools)):
            raise RuntimeError("Feishu fixed-command tool names must be non-empty and unique")
        command_ids.add(command_id)
        route_keys.add(route_key)
        for tool_name in tools:
            if tool_name in tool_routes:
                raise RuntimeError("Feishu fixed-command tool names must be globally unique")
            tool_routes[tool_name] = route_key
    return tool_routes


FIXED_FEISHU_ROUTE_KEYS = MappingProxyType(
    _validate_feishu_command_registrations(FEISHU_COMMAND_REGISTRATIONS)
)


def _automation_project_request(
    tool_name: str,
    *,
    mode: str = "automation_project",
    dynamic_inputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one code-owned route request without action/account arguments."""

    return {
        "tool_name": tool_name,
        "params": {},
        "mode": mode,
        "automation_route_key": FIXED_FEISHU_ROUTE_KEYS[tool_name],
        "dynamic_inputs": dict(dynamic_inputs or {}),
    }


def is_deprecated_split_command(text: str) -> bool:
    normalized = str(text or "").strip()
    return bool(DEPRECATED_SPLIT_COMMAND_RE.match(normalized))


def is_reserved_feishu_command_text(text: str) -> bool:
    """Return whether an exact message is already owned by a host route.

    Dynamic Service v2 contributions use this predicate while preparing their
    route batch.  It intentionally delegates to the same deterministic parser
    used at message time so admission cannot create a route that an earlier
    deterministic login or fixed command branch will always consume.
    The dispatch-forecast family is recognized before parsing because its
    selected fixed target depends on the current profile, while ownership does
    not.
    """

    normalized = _normalize_command_text(text)
    if not normalized:
        return False
    if normalized == QUOTE_PLUGIN_COMMAND:
        return False
    if is_unconditional_host_feishu_command_text(normalized):
        return True
    if parse_login_send_code_session(normalized):
        return True
    if DEPRECATED_SPLIT_COMMAND_RE.match(normalized):
        return True
    if DISPATCH_FORECAST_SYNC_RE.match(normalized):
        return True
    return (direct_tool_request_from_text(normalized) is not None
            or parse_transport_shortcut(normalized) is not None
            or parse_transport_intent(normalized) is not None)

ARRIVAL_STATS_RE = re.compile(
    r"^(?=.*统计)[\s统计到货数据刷新更新]+$"
)

SCAN_SYNC_RE = re.compile(
    r"^\s*(?:扫描(?:数据)?|执行\s*扫描(?:数据)?|开始\s*扫描(?:数据)?|(?:执行\s*)?获取并\s*扫描(?:数据)?|同步\s*扫描(?:数据)?|扫描\s*同步)\s*$",
    re.IGNORECASE,
)

ARRIVE_LIST_SYNC_RE = re.compile(
    r"^\s*(?:请|麻烦|帮我)?\s*(?:执行|运行|跑|同步|拉取|获取|更新|刷新)?\s*(?:一次|一下)?\s*(?:arrive[-_\s]*list|arrivelist|arrival[-_\s]*list|到货清单|预到达清单|预到达)\s*(?:脚本|同步|数据|任务|清单)?\s*$",
    re.IGNORECASE,
)

SEND_ORDER_SYNC_RE = re.compile(
    r"(?=.*(?:获取当日寄件数据|当日寄件数据|融辉寄件数据|TMS寄件数据|sync[-_\s]*daily[-_\s]*send[-_\s]*orders?)).*",
    re.IGNORECASE,
)

DISPATCH_FORECAST_SYNC_RE = re.compile(
    r"^\s*(?:请|麻烦|帮我)?\s*(?:执行|运行|跑|同步|拉取|获取|更新|刷新)?\s*(?:一次|一下)?\s*(?:(?:韵达|融辉)?\s*(?:网点)?派件量?预测|网点派件量预测主单表|应派预测)\s*(?:主单表|脚本|同步|数据|任务|清单)?\s*$",
    re.IGNORECASE,
)

YUNDA_PROFILE_HINT_RE = re.compile(r"(?:韵达|yunda|网点派件量预测主单表)", re.IGNORECASE)
YUNDA_SEND_WAYBILL_SYNC_RE = re.compile(
    r"(?=.*(?:韵达|yunda))(?=.*(?:寄件运单|寄件运单管理|send[-_\s]*waybills?)).*",
    re.IGNORECASE,
)
DATE_TEXT_RE = re.compile(
    r"(?P<year>20\d{2})\s*(?:年|-|/|\.)\s*(?P<month>\d{1,2})\s*(?:月|-|/|\.)\s*(?P<day>\d{1,2})\s*(?:日|号)?"
)
RONGHUI_PROFILE_HINT_RE = re.compile(r"(?:融辉|ronghui)", re.IGNORECASE)

CONFIRM_RE = re.compile(
    r"^\s*(?:确认|确定|是的|是|对|好的|好|执行|继续|同意|ok|yes|y)\s*[!！。.~]*\s*$",
    re.IGNORECASE,
)
CANCEL_RE = re.compile(
    r"^\s*(?:取消|否|不|不要|算了|放弃|拒绝|no|cancel|n)\s*[!！。.~]*\s*$",
    re.IGNORECASE,
)

LOGIN_SEND_CODE_RE = re.compile(
    r"^\s*(?:请|麻烦|帮我)?\s*(?:"
    r"(?:韵达|yunda|大祥|操作场|报价|价格|price|TMS|后台保存账号|后台保存|后台|系统|账号|账户|登录态)?\s*(?:重新)?(?:登录|登陆)(?:\s*(?:TMS|后台|系统|账号|账户|登录态))?"
    r"|(?:韵达|yunda|大祥|操作场|报价|价格|price|TMS|后台保存账号|后台保存|后台|系统|账号|账户|登录态)?\s*(?:重新)?(?:登录|登陆|验证|恢复|刷新)"
    r"|(?:韵达|yunda|大祥|操作场|报价|价格|price|TMS|后台保存账号|后台保存|后台|系统|账号|账户|登录态)?\s*(?:发送|发|获取|申请|重发|再发)\s*(?:短信)?验证码"
    r"|(?:韵达|yunda|大祥|操作场|报价|价格|price)?\s*(?:短信)?验证码(?:\s*(?:登录|登陆|验证))?"
    r")\s*$",
    re.IGNORECASE,
)
LOGIN_YUNDA_RE = re.compile(r"(?:韵达|yunda)", re.IGNORECASE)
LOGIN_DAXIANG_RE = re.compile(r"(?:大祥|报价|价格|price)", re.IGNORECASE)
LOGIN_OPERATOR_RE = re.compile(r"(?:操作场|后台|保存的账号|后台保存)", re.IGNORECASE)
LOGIN_CHOICE_DAXIANG_RE = re.compile(r"^\s*(?:1|大祥|大祥账号|报价账号|价格账号|price)\s*$", re.IGNORECASE)
LOGIN_CHOICE_OPERATOR_RE = re.compile(r"^\s*(?:2|操作场|操作场账号|后台账号|后台保存账号|默认账号)\s*$", re.IGNORECASE)
LOGIN_CHOICE_YUNDA_RE = re.compile(r"^\s*(?:3|韵达|韵达账号|yunda)\s*$", re.IGNORECASE)

AUTOMATION_PROFILE_STATUS_RE = re.compile(
    r"^\s*(?:当前)?(?:后台)?自动化(?:profile|Profile|状态)?\s*$|^\s*当前自动化状态\s*$",
    re.IGNORECASE,
)
AUTOMATION_PROFILE_SWITCH_RE = re.compile(
    r"^\s*(?:切换到|切换为|使用|启用)\s*(?P<profile>融辉|ronghui|韵达|yunda)\s*(?:后台)?自动化\s*$",
    re.IGNORECASE,
)

EXECUTION_REQUEST_RE = re.compile(
    r"(?:执行|运行|跑|同步|拉取|获取|更新|刷新|打卡|上报|统计|扫描|报价|查询|查|登录|登陆|验证码|arrive[-_\s]*list|arrivelist|到货清单|预到达清单)",
    re.IGNORECASE,
)
UNVERIFIED_EXECUTION_REPLY_RE = re.compile(
    r"(?:已完成|执行完成|同步完成|运行完成|执行结果|写入(?:MySQL|飞书|数据库|表格)|成功获取|成功拉取)",
    re.IGNORECASE,
)
NEGATED_EXECUTION_REPLY_RE = re.compile(
    r"(?:未执行|没有执行|无法执行|不能执行|没有权限|未调用|还没有调用|需要.*工具)",
    re.IGNORECASE,
)


VERIFY_CODE_RE = re.compile(r"^\s*([A-Za-z0-9]{4,8})\s*$")
BUSINESS_FINANCE_INTENT_RE = re.compile(r"(?:财务|收入|支出|收支|净变动|账本|流水|对账)")
BUSINESS_OPERATIONS_INTENT_RE = re.compile(r"(?:经营摘要|经营情况)")
BUSINESS_FINANCE_WRITE_RE = re.compile(r"(?:同步|导入|写入|新增|修改|删除|更新|调整)")
BUSINESS_FINANCE_DAY_RE = re.compile(
    r"(?<!\d)(?P<year>20\d{2})\s*(?:年|-|/|\.)\s*"
    r"(?P<month>\d{1,2})\s*(?:月|-|/|\.)\s*"
    r"(?P<day>\d{1,2})\s*(?:日|号)?(?!\d)"
)
BUSINESS_FINANCE_MONTH_RE = re.compile(
    r"(?<!\d)(?P<year>20\d{2})\s*(?:年|-|/)\s*(?P<month>\d{1,2})\s*(?:月)?(?!\d)"
)
BUSINESS_FINANCE_RECENT_DAYS_RE = re.compile(r"(?:最近|近)\s*(?P<days>\d{1,3})\s*天")
BUSINESS_FINANCE_RANGE_CONNECTOR_RE = re.compile(r"^\s*(?:到|至|[-~～—–－])\s*$")
BUSINESS_FINANCE_UNSUPPORTED_PERIOD_RE = re.compile(
    r"(?:近期|近几天|这段时间|本周|这周|上周|下周|本季度|这季度|上季度|"
    r"今年|本年|去年|明天|后天|前天|下个月|下月|年初|月初|月底|"
    r"截至|截止|以来|之后|以后|之前|以前|开始|往后|往前|最近(?!\s*\d))"
)
BUSINESS_FINANCE_UNSUPPORTED_SOURCE_RE = re.compile(
    r"(?:中通|顺丰|圆通|申通|极兔|邮政|EMS|德邦|京东|安能|跨越|"
    r"百世|优速|壹米滴答|天地华宇|货拉拉|菜鸟|DHL|UPS|FedEx)",
    re.IGNORECASE,
)
WRAPPING_QUOTES = (
    ("“", "”"),
    ("‘", "’"),
    ('"', '"'),
    ("'", "'"),
    ("「", "」"),
    ("『", "』"),
)


def _normalize_command_text(text: str) -> str:
    normalized = str(text or "").replace("\u200b", "").replace("\ufeff", "").strip()
    changed = True
    while changed and normalized:
        changed = False
        for left, right in WRAPPING_QUOTES:
            if normalized.startswith(left) and normalized.endswith(right):
                normalized = normalized[len(left): len(normalized) - len(right)].strip()
                changed = True
                break
    return normalized


def _finance_period_reply() -> dict[str, Any]:
    return {
        "reply": "请提供明确的财务查询期间，例如“今天财务”“昨天收入”或“2026-08-01 到 2026-08-31 财务”。"
    }


def _month_period(year: int, month: int, *, today: dt.date) -> tuple[dt.date, dt.date] | None:
    try:
        start = dt.date(year, month, 1)
    except ValueError:
        return None
    if month == 12:
        next_month = dt.date(year + 1, 1, 1)
    else:
        next_month = dt.date(year, month + 1, 1)
    end = next_month - dt.timedelta(days=1)
    if start <= today <= end:
        end = today
    return start, end


def business_finance_request_from_text(
    text: str,
    *,
    today: dt.date,
) -> dict[str, Any] | None:
    """Resolve a closed finance read request without allowing LLM date generation."""

    normalized = str(text or "").strip()
    if not BUSINESS_FINANCE_INTENT_RE.search(normalized):
        return None
    if not isinstance(today, dt.date):
        raise RuntimeError("today must be a date")
    if BUSINESS_FINANCE_WRITE_RE.search(normalized):
        return {"reply": "自然语言入口只支持只读财务查询，不能同步、导入或修改财务数据。"}
    if "融辉" in normalized or "韵达" in normalized or BUSINESS_FINANCE_UNSUPPORTED_SOURCE_RE.search(normalized):
        return {"reply": "财务查询按全公司总账汇总，暂不按平台拆分。"}
    if BUSINESS_FINANCE_UNSUPPORTED_PERIOD_RE.search(normalized):
        return _finance_period_reply()

    periods: list[tuple[dt.date, dt.date]] = []
    day_matches = list(BUSINESS_FINANCE_DAY_RE.finditer(normalized))
    if day_matches:
        if len(day_matches) > 2:
            return _finance_period_reply()
        if len(day_matches) == 2 and not BUSINESS_FINANCE_RANGE_CONNECTOR_RE.fullmatch(
            normalized[day_matches[0].end() : day_matches[1].start()]
        ):
            return _finance_period_reply()
        parsed_days: list[dt.date] = []
        for match in day_matches:
            try:
                parsed_days.append(
                    dt.date(
                        int(match.group("year")),
                        int(match.group("month")),
                        int(match.group("day")),
                    )
                )
            except ValueError:
                return _finance_period_reply()
        periods.append((parsed_days[0], parsed_days[-1]))
    month_matches = [
        match
        for match in BUSINESS_FINANCE_MONTH_RE.finditer(normalized)
        if not any(
            match.start() < day_match.end() and day_match.start() < match.end()
            for day_match in day_matches
        )
    ]
    for month_match in month_matches:
        month_period = _month_period(
            int(month_match.group("year")),
            int(month_match.group("month")),
            today=today,
        )
        if month_period is None:
            return _finance_period_reply()
        periods.append(month_period)

    for recent_match in BUSINESS_FINANCE_RECENT_DAYS_RE.finditer(normalized):
        days = int(recent_match.group("days"))
        if not 1 <= days <= 366:
            return _finance_period_reply()
        periods.append((today - dt.timedelta(days=days - 1), today))
    for _match in re.finditer(r"(?:本月|这个月|当月)", normalized):
        periods.append((today.replace(day=1), today))
    for _match in re.finditer(r"(?:上个月|上月)", normalized):
        previous_month_end = today.replace(day=1) - dt.timedelta(days=1)
        periods.append((previous_month_end.replace(day=1), previous_month_end))
    for _match in re.finditer(r"昨天", normalized):
        yesterday = today - dt.timedelta(days=1)
        periods.append((yesterday, yesterday))
    for _match in re.finditer(r"(?:今天|今日)", normalized):
        periods.append((today, today))

    if len(periods) != 1:
        return _finance_period_reply()
    start_date, end_date = periods[0]
    if start_date > end_date or (end_date - start_date).days + 1 > 366:
        return _finance_period_reply()
    return {"params": {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()}}


def business_operations_request_from_text(
    text: str,
    *,
    today: dt.date,
) -> dict[str, Any] | None:
    """Recognize the fixed operating-summary intent and reuse finance's closed dates."""

    normalized = str(text or "").strip()
    if not BUSINESS_OPERATIONS_INTENT_RE.search(normalized):
        return None
    # The finance parser owns all date, write-intent, source, and period rules.
    # Appending its intent token only selects that existing closed parser.
    return business_finance_request_from_text(f"{normalized} 财务", today=today)


def _extract_date_params(text: str) -> dict[str, str]:
    dates: list[str] = []
    for match in DATE_TEXT_RE.finditer(text):
        try:
            parsed = dt.date(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            )
        except ValueError:
            continue
        dates.append(parsed.isoformat())
    if len(dates) >= 2:
        return {"start_date": dates[0], "end_date": dates[1]}
    if len(dates) == 1:
        return {"target_date": dates[0]}
    return {}


def is_confirm_text(text: str) -> bool:
    return bool(CONFIRM_RE.match(str(text or "")))


def is_cancel_text(text: str) -> bool:
    return bool(CANCEL_RE.match(str(text or "")))


def parse_verify_code(text: str) -> str | None:
    match = VERIFY_CODE_RE.match(str(text or ""))
    return match.group(1) if match else None


def parse_login_send_code_session(text: str) -> str | None:
    normalized = _normalize_command_text(text)
    if not normalized or not LOGIN_SEND_CODE_RE.match(normalized):
        return None
    if LOGIN_YUNDA_RE.search(normalized):
        return "yunda"
    if LOGIN_DAXIANG_RE.search(normalized):
        return "price"
    if LOGIN_OPERATOR_RE.search(normalized):
        return "default"
    return "choice"


def parse_login_account_choice(text: str) -> str | None:
    normalized = _normalize_command_text(text)
    if LOGIN_CHOICE_DAXIANG_RE.match(normalized):
        return "price"
    if LOGIN_CHOICE_OPERATOR_RE.match(normalized):
        return "default"
    if LOGIN_CHOICE_YUNDA_RE.match(normalized):
        return "yunda"
    return None


def _automation_profile_from_text(text: str) -> str:
    if YUNDA_PROFILE_HINT_RE.search(text):
        return "yunda"
    if RONGHUI_PROFILE_HINT_RE.search(text):
        return "ronghui"
    try:
        from agent.automation_profile import get_current_profile

        return get_current_profile()
    except Exception:
        return "ronghui"


def is_execution_request(text: str) -> bool:
    return bool(EXECUTION_REQUEST_RE.search(_normalize_command_text(text)))


def looks_like_unverified_execution_reply(text: str) -> bool:
    content = str(text or "").strip()
    if not content:
        return False
    if NEGATED_EXECUTION_REPLY_RE.search(content):
        return False
    return bool(UNVERIFIED_EXECUTION_REPLY_RE.search(content))


def parse_number_token(raw_value: str, *, number_kind: str) -> float | None:
    value = str(raw_value or "").strip().lower()
    if not value:
        return None

    if number_kind == "weight":
        suffixes = ("kg", "公斤", "千克")
    elif number_kind == "volume":
        suffixes = ("m³", "m3", "m^3", "立方", "方")
    else:
        suffixes = ("元", "rmb", "cny")

    for suffix in suffixes:
        if value.endswith(suffix):
            value = value[: -len(suffix)].strip()
            break

    value = value.replace("，", "").replace(",", "")
    try:
        parsed = float(value)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) and parsed > 0 else None


def parse_volume_expression_token(raw_value: str) -> float | None:
    expression = re.sub(r"\s+", "", str(raw_value or "").strip())
    if not expression or ("*" not in expression and "+" not in expression):
        return None

    total = Decimal("0")
    try:
        for group in expression.split("+"):
            factors = [part.strip() for part in group.split("*") if part.strip()]
            if len(factors) != 4:
                return None
            length, width, height, quantity = (Decimal(factor) for factor in factors)
            if (
                not all(factor.is_finite() for factor in (length, width, height, quantity))
                or length <= 0
                or width <= 0
                or height <= 0
                or quantity <= 0
            ):
                return None
            total += length * width * height * quantity
    except (InvalidOperation, ValueError):
        return None

    # 不在这里取整：报价插件统一按两位小数取数，提前按三位取整会造成二次舍入（2026-11-19）。
    volume = (total / Decimal("1000000")).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return float(volume) if volume > 0 else None


def parse_volume_token(raw_value: str) -> float | None:
    parsed = parse_number_token(raw_value, number_kind="volume")
    if parsed is not None:
        return parsed
    return parse_volume_expression_token(raw_value)


def parse_price_request(text: str) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    if not raw:
        return None

    matched = PRICE_PREFIX_RE.match(raw)
    candidate = matched.group(1).strip() if matched else raw
    if not PRICE_SPLIT_RE.search(candidate):
        return None

    parts = [part.strip() for part in PRICE_SPLIT_RE.split(candidate)]
    if parts and not parts[-1]:
        parts.pop()
    if len(parts) < 2 or any(not part for part in parts):
        return None

    if (
        len(parts) >= 4
        and parse_number_token(parts[-3], number_kind="weight") is not None
        and parse_volume_token(parts[-2]) is not None
        and parse_number_token(parts[-1], number_kind="amount") is not None
    ):
        return None

    volume = None
    weight = parse_number_token(parts[-1], number_kind="weight")
    address = ",".join(parts[:-1]).strip()
    if len(parts) >= 3:
        possible_weight = parse_number_token(parts[-2], number_kind="weight")
        numeric_weight = re.fullmatch(
            r"[-+]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:e[-+]?\d+)?|inf(?:inity)?|nan)(?:\s*(?:kg|公斤|千克|斤))?",
            parts[-2], re.IGNORECASE,
        )
        if possible_weight is not None or numeric_weight:
            volume = parse_volume_token(parts[-1])
            if possible_weight is None or volume is None:
                return None
            weight = possible_weight
            address = ",".join(parts[:-2]).strip()

    if not address or weight is None:
        return None

    params: dict[str, Any] = {"address": address, "weight": weight}
    if volume is not None:
        params["volume"] = volume
    return params


def _tracking_provider(code: str, prefix: str = "") -> str | None:
    return validate_tracking_number(code, provider_hint=prefix).provider or None


def parse_tracking_request(text: str) -> dict[str, Any] | None:
    normalized = _normalize_command_text(text)
    if not normalized:
        return None
    match = TRACKING_QUERY_RE.match(normalized)
    prefix = ""
    if match:
        prefix = match.group("prefix") or ""
        code = match.group("code") or ""
    else:
        bare = BARE_TRACKING_RE.match(normalized)
        if not bare:
            return None
        code = bare.group("code") or ""
    validation = validate_tracking_number(code, provider_hint=prefix)
    if not validation.provider and not validation.error:
        return None
    params = validation.params()
    if validation.error:
        params["_local_result"] = {
            "success": False,
            **validation.error_result(),
        }
    return params


def direct_tool_request_from_text(text: str) -> dict[str, Any] | None:
    normalized = _normalize_command_text(text)
    if not normalized:
        return None

    switch_match = AUTOMATION_PROFILE_SWITCH_RE.match(normalized)
    if switch_match:
        profile = _automation_profile_from_text(str(switch_match.group("profile") or ""))
        return {
            "tool_name": "automation_profile",
            "params": {"action": "set", "profile": profile},
            "mode": "reply",
        }

    if AUTOMATION_PROFILE_STATUS_RE.match(normalized):
        return {
            "tool_name": "automation_profile",
            "params": {"action": "get"},
            "mode": "reply",
        }

    if parse_transport_intent(normalized) is not None:
        return None

    tracking_params = parse_tracking_request(normalized)
    if tracking_params:
        local_result = tracking_params.pop("_local_result", None)
        request = {
            "tool_name": "track_waybill",
            "params": tracking_params,
            "mode": "reply",
        }
        if local_result:
            request["local_result"] = local_result
        return request

    # A second numeric bill after a comma is not a quote weight. Let the
    # shared conversation reader authenticate and execute the entire list.
    if parse_transport_shortcut(normalized) is not None:
        return None
    if (PRICE_SPLIT_RE.search(normalized) and not PRICE_PREFIX_RE.match(normalized)
            and re.search(r"[0-9]{9,}\s*$", normalized)
            and len(re.findall(r"[0-9]{9,}", normalized)) > 1):
        # A mixed/negative request with several numbers is not a price
        # request either. Do not dispatch the last bill as a shipment weight.
        return None

    price_params = parse_price_request(normalized)
    price_intent = (price_params is not None or PRICE_PREFIX_RE.match(normalized)
                    or normalized in {"报价", "价格", "报价查询", "价格查询", QUOTE_PLUGIN_COMMAND}
                    or (PRICE_SPLIT_RE.search(normalized)
                        and re.search(r"[省市区县镇乡街路村]", PRICE_SPLIT_RE.split(normalized)[0])))
    if price_intent:
        request = {"tool_name": "quote_prices_v2", "params": {}, "mode": "service_v2_quote"}
        if price_params is None:
            request["local_result"] = {
                "success": False,
                "error": "请提供完整收货地址和重量（公斤），格式：地址，重量，体积。体积选填，不填按0.1立方米；填写时须大于0，也可用长*宽*高*件数（厘米）填写。",
            }
        else:
            request["runtime_inputs"] = price_params
        return request

    if SPLIT_PENDING_PROBLEM_UPLOAD_RE.match(normalized):
        return {
            **_automation_project_request(
                "preview_split_pending_problems",
                mode="automation_preview",
            ),
            "selection_intent": {
                "description": SPLIT_PENDING_PROBLEM_LABEL,
            },
        }

    if SELF_PICKUP_PROBLEM_UPLOAD_RE.match(normalized):
        return {
            **_automation_project_request(
                "preview_self_pickup_problems",
                mode="automation_preview",
            ),
            "confirm_intent": {
                "dynamic_inputs": {"dry_run": False},
                "description": SELF_PICKUP_PROBLEM_LABEL,
            },
        }

    if SCAN_SYNC_RE.match(normalized):
        return _automation_project_request("sync_scan_codes")

    if ARRIVE_LIST_SYNC_RE.match(normalized):
        return _automation_project_request("sync_arrive_list")

    if SEND_ORDER_SYNC_RE.search(normalized):
        return _automation_project_request(
            "sync_daily_send_orders",
            dynamic_inputs=_extract_date_params(normalized),
        )

    if YUNDA_SEND_WAYBILL_SYNC_RE.search(normalized):
        return _automation_project_request(
            "sync_yunda_send_waybills",
            dynamic_inputs=_extract_date_params(normalized),
        )

    if DISPATCH_FORECAST_SYNC_RE.match(normalized):
        profile = _automation_profile_from_text(normalized)
        if profile == "yunda":
            return _automation_project_request(
                "sync_yunda_dispatch_forecast",
                dynamic_inputs=_extract_date_params(normalized),
            )
        return _automation_project_request("sync_arrive_list")

    if ARRIVAL_STATS_RE.match(normalized):
        return _automation_project_request("sync_arrival_stats")
    return None


def format_tool_reply(tool_name: str, result: dict[str, Any]) -> str:
    if tool_name == "quote_prices_v2":
        return str(result.get("error") or "报价结果暂时无法读取，请重新发送完整查询。")
    if tool_name == "query_business_finance":
        return format_business_finance_reply(result)
    if tool_name == "query_automation_operations":
        return format_automation_operations_reply(result)
    if tool_name == "track_waybill":
        return format_track_waybill_reply(result)
    if tool_name == "get_price":
        return format_price_reply(result)
    if tool_name in {"preview_split_pending_problems", "split_pending_problem_upload"}:
        return format_split_pending_problem_upload_reply(result)
    if tool_name in {"preview_self_pickup_problems", "self_pickup_problem_upload"}:
        return format_self_pickup_problem_upload_reply(result)
    if tool_name == "sync_scan_codes":
        return format_scan_sync_reply(result)
    if tool_name == "sync_arrive_list":
        return format_arrive_list_sync_reply(result)
    if tool_name == "sync_daily_send_orders":
        return format_send_order_sync_reply(result)
    if tool_name == "sync_arrival_stats":
        return format_arrival_stats_reply(result)
    if tool_name == "sync_yunda_dispatch_forecast":
        return format_yunda_dispatch_forecast_reply(result)
    if tool_name == "sync_yunda_send_waybills":
        return format_yunda_send_waybills_reply(result)
    if tool_name == "automation_profile":
        return format_automation_profile_reply(result)
    if tool_name == "r7_arrival_checkin":
        return format_r7_arrival_checkin_reply(result)
    if tool_name == "r7_departure_checkin":
        return format_r7_departure_checkin_reply(result)
    return _format_generic_reply(result)


def format_tool_reply_messages(tool_name: str, result: dict[str, Any]) -> list[str]:
    if tool_name == "get_price":
        return format_price_reply_messages(result)
    return [format_tool_reply(tool_name, result)]


def _route_rows_newest_first(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    normalized = [row for row in rows if isinstance(row, dict)]
    return sorted(normalized, key=lambda row: str(row.get("scan_time") or row.get("time") or ""), reverse=True)


YUNDA_TRANSPORT_VOUCHER_RE = re.compile(r"\s*[，,;；]?\s*凭证号[:：].*$")
YUNDA_BRACKETED_SITE_RE = re.compile(r"【([^】]+)】")
YUNDA_NETWORK_HANDOFF_KEYWORDS = ("正发往", "发往", "上一站是")
YUNDA_PROBLEM_ROUTE_KEYWORDS = ("【问题】", "问题扫描", "运单调整审核", "问题件")
OPENING_ROUTE_KEYWORDS = ("开单", "揽收", "收件", "发件扫描", "发件")
DAXIANG_OPENING_STATIONS = {"邵阳大祥站", "邵阳大祥S站"}


def _strip_yunda_transport_voucher(description: str) -> str:
    stripped = YUNDA_TRANSPORT_VOUCHER_RE.sub("", description).strip()
    return stripped or description


def _clean_reply_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _route_station(row: dict[str, Any]) -> str:
    for key in ("scan_station", "station_name", "node_name", "current_station", "site_name"):
        value = _clean_reply_text(row.get(key))
        if value:
            return value
    return ""


def _route_description(row: dict[str, Any], payload_type: str) -> str:
    description = _clean_reply_text(row.get("description"))
    if payload_type == "yunda" and description:
        description = _strip_yunda_transport_voucher(description)
    return description or _clean_reply_text(row.get("status") or row.get("type")) or "无数据"


def _format_route_summary(title: str, row: dict[str, Any], payload_type: str) -> str:
    station = _route_station(row)
    scan_time = _clean_reply_text(row.get("scan_time") or row.get("time"))
    description = _route_description(row, payload_type)
    contact = _clean_reply_text(row.get("contact"))

    lines = [f"{title}："]
    if station:
        lines.append(f"网点信息：{station}")
    lines.append(f"扫描时间：{scan_time or '无数据'}")
    lines.append(f"路由信息：{description}")
    if contact or payload_type != "best":
        lines.append(f"货物跟踪查询电话：{contact or '无数据'}")
    return "\n".join(lines)


def _yunda_route_match_text(row: dict[str, Any]) -> str:
    values = [
        _clean_reply_text(row.get(key))
        for key in ("status", "type", "description", "scan_station")
        if _clean_reply_text(row.get(key))
    ]
    return " ".join(values)


def _is_yunda_problem_route(row: dict[str, Any]) -> bool:
    route_text = _yunda_route_match_text(row)
    return any(keyword in route_text for keyword in YUNDA_PROBLEM_ROUTE_KEYWORDS)


def _is_yunda_network_handoff_route(row: dict[str, Any]) -> bool:
    if _is_yunda_problem_route(row):
        return False
    description = _route_description(row, "yunda")
    bracketed_sites = [
        site
        for site in YUNDA_BRACKETED_SITE_RE.findall(description)
        if site and site not in {"问题"}
    ]
    return len(bracketed_sites) >= 2 and any(
        keyword in description for keyword in YUNDA_NETWORK_HANDOFF_KEYWORDS
    )


def _latest_route_rows_for_reply(rows_newest_first: list[dict[str, Any]], payload_type: str) -> list[dict[str, Any]]:
    if not rows_newest_first:
        return []
    if payload_type != "yunda" or not _is_yunda_problem_route(rows_newest_first[0]):
        return rows_newest_first[:1]

    selected: list[dict[str, Any]] = []
    for row in rows_newest_first:
        selected.append(row)
        if len(selected) > 1 and _is_yunda_network_handoff_route(row):
            break
    return selected


def _latest_route_title(index: int) -> str:
    return "最新路由" if index == 0 else f"前序路由{index}"


def _oldest_opening_route(rows_newest_first: list[dict[str, Any]]) -> dict[str, Any]:
    rows_oldest_first = list(reversed(rows_newest_first))
    for row in rows_oldest_first:
        route_text = " ".join(
            _clean_reply_text(row.get(key))
            for key in ("status", "type", "description")
            if _clean_reply_text(row.get(key))
        )
        if any(keyword in route_text for keyword in OPENING_ROUTE_KEYWORDS):
            return row
    return rows_oldest_first[0] if rows_oldest_first else {}


def _waybill_stub(payload: dict[str, Any]) -> dict[str, Any]:
    stub = payload.get("waybill_stub")
    return stub if isinstance(stub, dict) else {}


def _waybill_info_value(payload: dict[str, Any], *labels: str) -> str:
    wanted = {label.strip() for label in labels if label.strip()}
    sections = payload.get("waybill_info")
    if not isinstance(sections, list):
        return ""
    for section in sections:
        if not isinstance(section, dict):
            continue
        items = section.get("items")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            if _clean_reply_text(item.get("label")) in wanted:
                value = _clean_reply_text(item.get("value"))
                if value:
                    return value
    return ""


def _pieces_text(payload: dict[str, Any]) -> str:
    stub = _waybill_stub(payload)
    arrival_progress = payload.get("arrival_progress")
    expected_quantity = ""
    if isinstance(arrival_progress, dict):
        expected_quantity = _piece_count_text(arrival_progress.get("expected_quantity"))
    return (
        _clean_reply_text(stub.get("pieces"))
        or _clean_reply_text(stub.get("quantity"))
        or expected_quantity
        or _waybill_info_value(payload, "件数", "开单件数", "货物件数")
    )


def _cargo_weight_line(payload: dict[str, Any]) -> str:
    if payload.get("type") == "best":
        key, label = "billable_weight", "计费重量"
    else:
        key, label = "settlement_weight", "结算重量"
    text = _clean_reply_text(_waybill_stub(payload).get(key)) or _waybill_info_value(payload, label)
    if not text:
        value = "查询失败" if payload.get("waybill_detail_error") else "无数据"
    else:
        match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(?:kg|公斤|千克)?", text, flags=re.IGNORECASE)
        value = f"{match.group(1)} 公斤" if match else "重量格式异常"
    return f"{label}：{value}"


def _recipient_text(payload: dict[str, Any]) -> str:
    stub = _waybill_stub(payload)
    name = _clean_reply_text(stub.get("recipient_name")) or _waybill_info_value(payload, "收货人", "收件人")
    phone = _clean_reply_text(stub.get("recipient_phone")) or _waybill_info_value(payload, "收货电话", "收件电话")
    extension = (
        _clean_reply_text(stub.get("recipient_phone_extension"))
        or _clean_reply_text(stub.get("recipient_extension"))
        or _clean_reply_text(stub.get("recipient_ext_no"))
        or _waybill_info_value(payload, "收件人分机号", "收货人分机号", "收件分机号", "收货分机号", "分机号")
    )
    extension_text = ""
    if extension and extension not in phone and not any(marker in phone for marker in ("分机", "转")):
        extension_text = f"分机号：{extension}"
    return " ".join(part for part in (name, phone, extension_text) if part)


def _recipient_address_text(payload: dict[str, Any]) -> str:
    stub = _waybill_stub(payload)
    return (
        _clean_reply_text(stub.get("recipient_address"))
        or _clean_reply_text(stub.get("disp_address"))
        or _waybill_info_value(payload, "收货地址", "收件地址")
    )


def _goods_name_text(payload: dict[str, Any]) -> str:
    stub = _waybill_stub(payload)
    return _clean_reply_text(stub.get("goods_name")) or _waybill_info_value(
        payload,
        "货物名称",
        "货物名",
        "品名",
        "物品名称",
    )


def _package_type_text(payload: dict[str, Any]) -> str:
    text = _clean_reply_text(_waybill_stub(payload).get("package_type")) or _waybill_info_value(payload, "包装类型")
    return text or ("查询失败" if payload.get("waybill_detail_error") else "无数据")


def _destination_site_text(payload: dict[str, Any]) -> str:
    stub = _waybill_stub(payload)
    return (
        _clean_reply_text(stub.get("disp_site"))
        or _clean_reply_text(stub.get("destination_station"))
        or _clean_reply_text(stub.get("destination_site"))
        or _waybill_info_value(payload, "目的站点", "目的网点", "目的地")
    )


def _delivery_method_text(payload: dict[str, Any]) -> str:
    stub = _waybill_stub(payload)
    return _clean_reply_text(stub.get("delivery_method")) or _waybill_info_value(
        payload,
        "派送方式",
        "送货方式",
        "运输方式",
    )


def _piece_count_text(value: Any) -> str:
    text = _clean_reply_text(value)
    if not text:
        return ""
    return text if text.endswith("件") else f"{text} 件"


def _ronghui_arrived_pieces(payload: dict[str, Any]) -> str:
    arrival_progress = payload.get("arrival_progress")
    if isinstance(arrival_progress, dict) and arrival_progress.get("arrived_quantity") not in (None, ""):
        return _piece_count_text(arrival_progress.get("arrived_quantity"))
    return ""


def _payment_type_text(payload: dict[str, Any]) -> str:
    stub = _waybill_stub(payload)
    return _clean_reply_text(stub.get("payment_type")) or _waybill_info_value(payload, "付款方式", "支付类型")


def _to_pay_amount_text(payload: dict[str, Any]) -> str:
    """The to-pay amount, or empty when the waybill has none (blank or zero)."""
    stub = _waybill_stub(payload)
    text = _clean_reply_text(stub.get("to_pay_amount")) or _waybill_info_value(payload, "到付款", "到付金额")
    try:
        if Decimal(text.removesuffix("元").strip()) <= 0:
            return ""
    except (InvalidOperation, ValueError):
        return text
    return text if text.endswith("元") else f"{text} 元"


def _is_daxiang_opening_route(opening_route: dict[str, Any]) -> bool:
    station = _route_station(opening_route)
    return station in DAXIANG_OPENING_STATIONS


def _format_waybill_summary(payload: dict[str, Any], opening_route: dict[str, Any] | None = None) -> str:
    payload_type = _clean_reply_text(payload.get("type"))
    show_cargo_details = payload_type in {"ronghui_tms", "ronghui", "yunda", "best"}
    pieces = _pieces_text(payload)
    recipient = _recipient_text(payload)

    to_pay_amount = _to_pay_amount_text(payload)
    site_phone = ""
    if payload_type == "best":
        site_phone = (_clean_reply_text(_waybill_stub(payload).get("disp_site_phone"))
                      or _clean_reply_text(payload.get("disp_site_phone_notice")))
    lines = [
        "货物信息：",
        f"货物名称：{_goods_name_text(payload) or '无数据'}",
        *([f"包装类型：{_package_type_text(payload)}"] if show_cargo_details else []),
        f"货物件数：{pieces or '无数据'}",
        *([_cargo_weight_line(payload)] if show_cargo_details else []),
        f"目的站点：{_destination_site_text(payload) or '无数据'}",
        *([f"派送网点电话：{site_phone}"] if site_phone else []),
        f"派送方式：{_delivery_method_text(payload) or '无数据'}",
        f"付款方式：{_payment_type_text(payload) or '无数据'}",
        *([f"到付金额：{to_pay_amount}"] if to_pay_amount else []),
        f"收货人：{recipient or '无数据'}",
        f"收货地址：{_recipient_address_text(payload) or '无数据'}",
    ]
    for key in ("waybill_detail_error", "recipient_notice"):
        if notice := _clean_reply_text(payload.get(key)):
            lines.append(notice)
    if payload_type in {"ronghui_tms", "ronghui"} and not _is_daxiang_opening_route(opening_route or {}):
        arrived = _ronghui_arrived_pieces(payload)
        lines.append(f"开单/到达：{pieces or '无数据'} / {arrived or '无数据'}")
    return "\n".join(lines)


def _fit_feishu_text(lines: list[str], total_rows: int, *, max_bytes: int = 4000) -> str:
    output: list[str] = []
    for line in lines:
        candidate = "\n\n".join([*output, line]) if output else line
        if len(candidate.encode("utf-8")) <= max_bytes:
            output.append(line)
            continue
        break
    if len(output) == len(lines):
        return "\n\n".join(output)
    shown_rows = max(0, len(output) - 1)
    suffix = f"...（内容过长，已截断，显示最新 {shown_rows}/{total_rows} 条）"
    while output and len("\n\n".join([*output, suffix]).encode("utf-8")) > max_bytes:
        output.pop()
    return "\n\n".join([*output, suffix]) if output else suffix


def format_track_waybill_reply(result: dict[str, Any]) -> str:
    if not result.get("success", False):
        return f"单号查询失败：{str(result.get('error') or '执行失败').strip()}"
    payload = result.get("data")
    if not isinstance(payload, dict):
        return f"单号查询：{payload}"
    if payload.get("error"):
        return f"单号查询失败：{payload['error']}"

    tracking_number = str(payload.get("tracking_number") or payload.get("requested_tracking_number") or "").strip()
    lines = [f"查询单号：{tracking_number}" if tracking_number else "查询单号："]
    rows = _route_rows_newest_first(
        payload.get("route_rows")
        or payload.get("tracks")
    )
    payload_type = _clean_reply_text(payload.get("type"))
    if payload_type == "best":
        if payload.get("found") is False:
            lines.append(f"百世快运未查到该单号，请核对单号。如为韵达件，请发送“韵达 {tracking_number}”。")
            return "\n\n".join(lines)
        lines[0] += "（百世快运）"
        if rows:
            # Multiple events can share a timestamp. Preserve all tied scans.
            newest, oldest = rows[0].get("scan_time"), rows[-1].get("scan_time")
            for row in rows:
                when = row.get("scan_time")
                if when == newest or when == oldest:
                    title = "最新路由" if when == newest else "最早路由"
                    lines.append(_format_route_summary(title, row, payload_type))
        else:
            lines.append("百世快运暂无扫描记录。")
        if _waybill_stub(payload):
            lines.append(_format_waybill_summary(payload))
        return _fit_feishu_text(lines, len(rows))

    if not rows:
        contact = payload.get("contact")
        if isinstance(contact, dict) and contact.get("note"):
            lines.append(str(contact.get("note")).strip())
            return "\n\n".join(lines)
        lines.append("暂无路由信息")
        if payload_type == "yunda" and any(
            value for key, value in _waybill_stub(payload).items() if key != "waybill_no"
        ):
            lines.append(_format_waybill_summary(payload))
        return _fit_feishu_text(lines, 0)

    opening_route = _oldest_opening_route(rows)
    for index, row in enumerate(_latest_route_rows_for_reply(rows, payload_type)):
        lines.append(_format_route_summary(_latest_route_title(index), row, payload_type))
    lines.append(_format_route_summary("最初开单路由", opening_route, payload_type))
    lines.append(_format_waybill_summary(payload, opening_route))
    return _fit_feishu_text(lines, len(rows))


def format_automation_profile_reply(result: dict[str, Any]) -> str:
    if not result.get("success", False):
        return f"自动化 Profile 操作失败：{str(result.get('error') or '执行失败').strip()}"
    payload = result.get("data") if isinstance(result.get("data"), dict) else {}
    label = str(payload.get("label") or payload.get("profile") or "").strip()
    profile = str(payload.get("profile") or "").strip()
    if payload.get("action") == "set":
        return f"已切换到：{label or profile}"
    return f"当前自动化：{label or profile or '融辉自动化'}"


def format_send_order_sync_reply(result: dict[str, Any]) -> str:
    if not result.get("success", False):
        error_text = str(result.get("error") or "融辉寄件数据同步失败").strip()
        return f"融辉寄件数据同步失败：{error_text}"
    payload = result.get("data")
    if not isinstance(payload, dict):
        return f"融辉寄件数据同步：{payload}"
    if payload.get("error"):
        return f"融辉寄件数据同步失败：{payload['error']}"
    lines = ["融辉寄件数据同步已完成"]
    if payload.get("start_date") and payload.get("end_date"):
        lines.append(f"发件日期范围：{payload['start_date']} 至 {payload['end_date']}")
        if payload.get("days") not in (None, ""):
            lines.append(f"同步天数：{payload['days']}")
    for label, key in (
        ("发件日期", "target_date"),
        ("接口原始记录", "raw_fetched"),
        ("拉取记录", "fetched"),
        ("跳过回单号", "skipped_receipt_like"),
        ("更新记录", "updates"),
        ("新增记录", "creates"),
        ("删除旧记录", "deleted"),
        ("写入记录", "written"),
        ("SQL写入", "sql_upserted"),
        ("SQL删除旧记录", "sql_deleted_stale"),
        ("电子表格写入", "sheet_rows"),
    ):
        value = payload.get(key)
        if value not in (None, ""):
            lines.append(f"{label}：{value}")
    return "\n".join(lines)


def format_yunda_dispatch_forecast_reply(result: dict[str, Any]) -> str:
    if not result.get("success", False):
        error_text = str(result.get("error") or "韵达派件预测同步失败").strip()
        return f"韵达派件预测同步失败：{error_text}"
    payload = result.get("data")
    if not isinstance(payload, dict):
        return f"韵达派件预测同步：{payload}"
    if payload.get("error"):
        return f"韵达派件预测同步失败：{payload['error']}"
    lines = ["韵达派件预测同步已完成"]
    for label, key in (
        ("应派时间", "target_date"),
        ("接口总数", "total"),
        ("拉取记录", "fetched"),
        ("删除旧记录", "deleted"),
        ("写入记录", "written"),
    ):
        value = payload.get(key)
        if value not in (None, ""):
            lines.append(f"{label}：{value}")
    return "\n".join(lines)


def format_yunda_send_waybills_reply(result: dict[str, Any]) -> str:
    if not result.get("success", False):
        error_text = str(result.get("error") or "韵达寄件运单同步失败").strip()
        return f"韵达寄件运单同步失败：{error_text}"
    payload = result.get("data")
    if not isinstance(payload, dict):
        return f"韵达寄件运单同步：{payload}"
    if payload.get("error"):
        return f"韵达寄件运单同步失败：{payload['error']}"
    lines = ["韵达寄件运单同步已完成"]
    if payload.get("start_date") and payload.get("end_date"):
        lines.append(f"寄件日期范围：{payload['start_date']} 至 {payload['end_date']}")
        if payload.get("days") not in (None, ""):
            lines.append(f"同步天数：{payload['days']}")
    for label, key in (
        ("寄件日期", "target_date"),
        ("接口总数", "total"),
        ("拉取记录", "fetched"),
        ("更新记录", "updates"),
        ("新增记录", "creates"),
        ("写入记录", "written"),
        ("SQL写入", "sql_upserted"),
        ("SQL删除旧记录", "sql_deleted_stale"),
    ):
        value = payload.get(key)
        if value not in (None, ""):
            lines.append(f"{label}：{value}")
    return "\n".join(lines)


def format_r7_departure_checkin_reply(result: dict[str, Any]) -> str:
    payload = result.get("data")
    if not isinstance(payload, dict):
        payload = {}

    if not result.get("success", False) or payload.get("ok") is False:
        error_text = str(
            payload.get("message")
            or payload.get("error")
            or result.get("error")
            or "执行失败"
        ).strip()
        lines = [f"R7 发车打卡失败：{error_text}"]
        stage = str(payload.get("stage") or "").strip()
        if stage:
            lines.append(f"阶段：{stage}")
        detail = payload.get("detail")
        if isinstance(detail, dict):
            departure_time = str(detail.get("departure_time") or "").strip()
            class_name = str(detail.get("class_name") or "").strip()
            plate_numbers = detail.get("plate_numbers")
            if class_name:
                lines.append(f"班次：{class_name}")
            if departure_time:
                lines.append(f"计划发车：{departure_time}")
            if plate_numbers:
                if isinstance(plate_numbers, list):
                    lines.append(f"车牌：{', '.join(str(item) for item in plate_numbers)}")
                else:
                    lines.append(f"车牌：{plate_numbers}")
            errors = detail.get("errors")
            if isinstance(errors, list) and errors:
                for item in errors[:3]:
                    if not isinstance(item, dict):
                        continue
                    plate = str(item.get("plate_number") or "").strip()
                    match_count = item.get("match_count")
                    if plate and match_count not in (None, ""):
                        lines.append(f"命中数：{plate}={match_count}")
        return "\n".join(lines)

    if payload.get("skipped"):
        lines = [f"R7 发车打卡已跳过：{payload.get('message') or '当天成功次数已达上限'}"]
        detail = payload.get("detail")
        if isinstance(detail, dict):
            business_date = str(detail.get("business_date") or "").strip()
            success_count = str(detail.get("success_count_today") or "").strip()
            daily_limit = str(detail.get("daily_success_limit") or "").strip()
            if business_date:
                lines.append(f"日期：{business_date}")
            if success_count and daily_limit:
                lines.append(f"今日成功：{success_count}/{daily_limit}")
        return "\n".join(lines)

    lines = ["R7 发车打卡已完成"]
    detail = payload.get("detail")
    if isinstance(detail, dict):
        for label, key in (
            ("班次", "class_name"),
            ("计划发车", "departure_time"),
            ("目标状态", "status_text"),
            ("验证状态", "verify_status_text"),
            ("今日成功", "success_count_today"),
            ("一天次数", "daily_success_limit"),
        ):
            value = str(detail.get(key) or "").strip()
            if value:
                lines.append(f"{label}：{value}")
        plate_numbers = detail.get("plate_numbers")
        if isinstance(plate_numbers, list) and plate_numbers:
            lines.append(f"车牌：{', '.join(str(item) for item in plate_numbers)}")
    cost_sec = payload.get("cost_sec")
    if cost_sec not in (None, ""):
        lines.append(f"耗时：{cost_sec} 秒")
    return "\n".join(lines)


def format_r7_arrival_checkin_reply(result: dict[str, Any]) -> str:
    payload = result.get("data")
    if not isinstance(payload, dict):
        payload = {}

    if not result.get("success", False) or payload.get("ok") is False:
        error_text = str(
            payload.get("message")
            or payload.get("error")
            or result.get("error")
            or "执行失败"
        ).strip()
        lines = [f"R7 到达打卡失败：{error_text}"]
        stage = str(payload.get("stage") or "").strip()
        if stage:
            lines.append(f"阶段：{stage}")
        detail = payload.get("detail")
        if isinstance(detail, dict):
            task_no = str(detail.get("task_no") or detail.get("task_number") or "").strip()
            status_text = str(detail.get("status_text") or "").strip()
            if task_no:
                lines.append(f"任务号：{task_no}")
            if status_text:
                lines.append(f"目标状态：{status_text}")
        return "\n".join(lines)

    if payload.get("skipped"):
        lines = [f"R7 到达打卡已跳过：{payload.get('message') or '当天成功次数已达上限'}"]
        detail = payload.get("detail")
        if isinstance(detail, dict):
            business_date = str(detail.get("business_date") or "").strip()
            success_count = str(detail.get("success_count_today") or "").strip()
            daily_limit = str(detail.get("daily_success_limit") or "").strip()
            if business_date:
                lines.append(f"日期：{business_date}")
            if success_count and daily_limit:
                lines.append(f"今日成功：{success_count}/{daily_limit}")
        return "\n".join(lines)

    lines = ["R7 到达打卡已完成"]
    stage = str(payload.get("stage") or "").strip()
    if stage:
        lines.append(f"阶段：{stage}")
    detail = payload.get("detail")
    if isinstance(detail, dict):
        for label, key in (
            ("任务号", "task_no"),
            ("目标状态", "status_text"),
            ("验证状态", "verify_status_text"),
            ("当前状态", "verify_status"),
            ("计划发车", "departure_time"),
            ("今日成功", "success_count_today"),
            ("一天次数", "daily_success_limit"),
        ):
            value = str(detail.get(key) or "").strip()
            if value:
                lines.append(f"{label}：{value}")
    cost_sec = payload.get("cost_sec")
    if cost_sec not in (None, ""):
        lines.append(f"耗时：{cost_sec} 秒")
    return "\n".join(lines)


def _scan_sync_batch_error(raw: Any) -> str:
    if not isinstance(raw, dict):
        return str(raw or "未知错误").strip()
    for key in ("error", "message"):
        value = raw.get(key)
        if value:
            return str(value).strip()
    for nested_key in ("data", "detail", "raw"):
        nested = raw.get(nested_key)
        if isinstance(nested, dict):
            nested_text = _scan_sync_batch_error(nested)
            if nested_text and nested_text != "未知错误":
                return nested_text
    return "未知错误"


def format_scan_sync_reply(result: dict[str, Any]) -> str:
    if not result.get("success", False):
        error_text = str(result.get("error") or "扫描失败").strip()
        return f"扫描任务失败：{error_text}"

    payload = result.get("data")
    if not isinstance(payload, dict):
        return f"扫描任务：{payload}"
    batch_results = payload.get("batch_results")
    failed_batches = []
    if isinstance(batch_results, list):
        failed_batches = [
            row for row in batch_results
            if isinstance(row, dict) and not row.get("ok")
        ]
    if payload.get("error"):
        lines = [f"扫描任务失败：{payload['error']}"]
        failed_batch = payload.get("failed_batch")
        if failed_batch not in (None, ""):
            lines.append(f"停止批次：第 {failed_batch} 批")
        for row in failed_batches[:5]:
            lines.append(
                f"- 第 {row.get('batch', '?')} 批："
                f"{_scan_sync_batch_error(row.get('raw'))[:120]}"
            )
        return "\n".join(lines)
    if failed_batches:
        lines = [f"扫描任务失败：检测到 {len(failed_batches)} 个失败批次"]
        for row in failed_batches[:5]:
            lines.append(
                f"- 第 {row.get('batch', '?')} 批："
                f"{_scan_sync_batch_error(row.get('raw'))[:120]}"
            )
        return "\n".join(lines)

    lines = ["扫描任务按计划完成" if payload.get("truncated") else "扫描任务已完成"]
    for label, key in (
        ("拉取扫描记录", "fetched"),
        ("刷新扫描索引", "normalized"),
        ("待扫描子单", "child_items"),
        ("scan_next 批次", "batches"),
    ):
        value = payload.get(key)
        if value is not None:
            lines.append(f"{label}：{value}")

    scan_index_result = payload.get("scan_index_result")
    if isinstance(scan_index_result, dict) and scan_index_result.get("replaced") is not None:
        lines.append(f"索引写入：{scan_index_result.get('replaced')}")

    if isinstance(batch_results, list):
        lines.append("scan_next 结果：全部成功")

    omitted_items = payload.get("omitted_items")
    if omitted_items not in (None, "", 0):
        lines.append(f"未排入本次扫描：{omitted_items}")

    skipped_signed_count = payload.get("skipped_signed_count")
    if skipped_signed_count not in (None, "", 0):
        lines.append(f"已签收或今日已扫描跳过：{skipped_signed_count}")

    flow_result = payload.get("flow_result")
    if isinstance(flow_result, dict):
        if flow_result.get("skipped"):
            lines.append("后续流程：已跳过")
        elif flow_result.get("ok"):
            lines.append("后续流程：已触发")
        elif flow_result.get("error"):
            lines.append(f"后续流程：失败：{str(flow_result.get('error'))[:80]}")
    return "\n".join(lines)


def format_arrive_list_sync_reply(result: dict[str, Any]) -> str:
    if not result.get("success", False):
        error_text = str(result.get("error") or "到货清单同步失败").strip()
        return f"到货清单同步失败：{error_text}"

    payload = result.get("data")
    if not isinstance(payload, dict):
        return f"到货清单同步：{payload}"
    if payload.get("error"):
        return f"到货清单同步失败：{payload['error']}"

    lines = ["到货清单同步已完成"]
    for label, key in (
        ("派件预报", "fetched"),
        ("主单数", "bill_codes"),
        ("跳过回单号", "skipped_receipt_like"),
        ("基础清单", "detail_records"),
    ):
        value = payload.get(key)
        if value is not None:
            lines.append(f"{label}：{value}")

    mysql_result = payload.get("mysql_result")
    if isinstance(mysql_result, dict):
        replaced = mysql_result.get("replaced")
        if mysql_result.get("skipped") and replaced is not None:
            lines.append(f"MySQL：演练未写入，预计覆盖 {replaced}")
        elif replaced is not None:
            lines.append(f"MySQL：覆盖 {replaced}")
        elif mysql_result.get("error"):
            lines.append(f"MySQL：失败：{str(mysql_result.get('error'))[:80]}")

    def _append_sheet_summary(label: str, section: Any) -> None:
        if not isinstance(section, dict):
            return
        if section.get("error"):
            lines.append(f"{label}：失败：{str(section.get('error'))[:80]}")
            return
        rows = section.get("rows")
        if section.get("skipped"):
            if rows is not None:
                lines.append(f"{label}：演练未写入，预计 {rows} 行")
            else:
                lines.append(f"{label}：演练未写入")
            return
        if rows is not None:
            lines.append(f"{label}：写入 {rows} 行")
        elif section.get("ok") is not None:
            lines.append(f"{label}：{'成功' if section.get('ok') else '失败'}")

    _append_sheet_summary("主飞书表", payload.get("primary_result"))
    _append_sheet_summary("副飞书表", payload.get("secondary_result"))
    return "\n".join(lines)


def format_arrival_stats_reply(result: dict[str, Any]) -> str:
    if not result.get("success", False):
        error_text = str(result.get("error") or "统计失败").strip()
        return f"统计到货数据失败：{error_text}"

    payload = result.get("data")
    if not isinstance(payload, dict):
        return f"统计到货数据：{payload}"
    if payload.get("error"):
        return f"统计到货数据失败：{payload['error']}"

    def _summary(section: dict[str, Any] | Any) -> str:
        if not isinstance(section, dict):
            return "未知"
        if section.get("skipped"):
            reason = section.get("reason") or "已跳过"
            return f"跳过（{reason}）"
        if section.get("error"):
            return f"失败：{str(section['error'])[:60]}"
        if section.get("ok") is False:
            return "失败"
        return "成功"

    records = payload.get("records")
    main_trackings = payload.get("main_trackings")
    count_result = payload.get("count_result") or {}
    arrived_nonzero = count_result.get("arrived_nonzero") if isinstance(count_result, dict) else None

    lines = ["统计到货数据已完成"]
    if main_trackings is not None:
        lines.append(f"扫描索引主单：{main_trackings}")
    if records is not None:
        lines.append(f"统计主单记录：{records}")
    if arrived_nonzero is not None:
        lines.append(f"已到货主单：{arrived_nonzero}")
    lines.append(f"主统计表：{_summary(payload.get('primary_result'))}")
    lines.append(f"副统计表：{_summary(payload.get('secondary_result'))}")
    lines.append(f"未齐货物表：{_summary(payload.get('pending_result'))}")
    lines.append(f"分批及有发未到表：{_summary(payload.get('split_pending_result'))}")
    lines.append(f"归档快照：{_summary(payload.get('archive_result'))}")
    return "\n".join(lines)


def format_split_pending_problem_upload_reply(result: dict[str, Any]) -> str:
    if result.get("success") is False:
        error_text = str(result.get("error") or "上传失败").strip()
        return f"{SPLIT_PENDING_PROBLEM_LABEL}失败：{error_text}"

    payload = result.get("data") if "success" in result else result
    if not isinstance(payload, dict):
        return f"{SPLIT_PENDING_PROBLEM_LABEL}：{payload}"
    if payload.get("error"):
        return f"{SPLIT_PENDING_PROBLEM_LABEL}失败：{payload['error']}"

    stage = str(payload.get("stage") or "").strip()
    candidate_count = int(payload.get("candidate_count") or 0)
    type_counts = payload.get("type_counts") if isinstance(payload.get("type_counts"), dict) else {}
    split_count = int(type_counts.get("少货/分批") or 0)
    pending_count = int(type_counts.get("有发未到") or 0)

    if stage == "dry_run":
        candidates = payload.get("candidates") if isinstance(payload.get("candidates"), list) else []
        hidden_completed = int(payload.get("hidden_completed_count") or 0)
        if not candidates:
            return (
                f"{SPLIT_PENDING_PROBLEM_LABEL}：当前没有可执行运单。"
                f"已隐藏完整成功 {hidden_completed} 单。"
            )
        lines = [
            f"待执行{SPLIT_PENDING_PROBLEM_LABEL}候选 {candidate_count} 单",
            f"少货/分批：{split_count}",
            f"有发未到：{pending_count}",
            f"已隐藏完整成功：{hidden_completed}",
            "本次仅预览，未写目标表、数据库或融辉。",
        ]
        for item in candidates[:20]:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"- {item.get('bill_code')} [{item.get('status')}] {item.get('problem_type')}，"
                f"已到{item.get('arrived_quantity')}/应到{item.get('expected_quantity')}件"
            )
        if candidate_count > 20:
            lines.append(f"... 其余 {candidate_count - 20} 单已省略")
        lines.append("")
        lines.append('回复“确认”直接执行全部；如需部分上传，请输入序号，例如“2”“1,3,5”或“2-4”。10 分钟内有效。')
        return "\n".join(lines)

    if stage in {"selection_required", "preview_expired"}:
        return str(payload.get("message") or payload.get("error") or "请重新发送“分批”")

    saved = int(payload.get("saved_bills") or 0)
    failed = int(payload.get("failed_bills") or 0)
    database_rows = int(payload.get("database_rows") or 0)
    target_rows = int(payload.get("target_sheet_rows") or 0)
    failed_codes = payload.get("failed_bill_codes") if isinstance(payload.get("failed_bill_codes"), list) else []
    results = payload.get("results") if isinstance(payload.get("results"), list) else []
    lines = [
        f"{SPLIT_PENDING_PROBLEM_LABEL}执行完成",
        f"当前未齐：{candidate_count}",
        f"少货/分批：{split_count}",
        f"有发未到：{pending_count}",
        f"目标 Sheet：{target_rows} 行",
        f"数据库快照：{database_rows} 行",
        f"融辉成功：{saved}",
        f"融辉失败：{failed}",
    ]
    if failed_codes:
        head = ", ".join(str(code) for code in failed_codes[:10])
        if len(failed_codes) > 10:
            head += f" 等 {len(failed_codes)} 单"
        lines.append(f"失败单号：{head}")
    failed_results = [
        item for item in results
        if isinstance(item, dict) and not item.get("complete")
    ]
    if failed_results:
        lines.append("失败原因：")
        for item in failed_results[:5]:
            bill_code = str(item.get("bill_code") or "?")
            complaint = item.get("complaint") if isinstance(item.get("complaint"), dict) else {}
            problem_item = item.get("problem_item") if isinstance(item.get("problem_item"), dict) else {}
            error_text = str(
                complaint.get("error")
                or complaint.get("message")
                or problem_item.get("error")
                or problem_item.get("message")
                or "步骤未完整成功"
            ).replace("\n", " ")
            if len(error_text) > 160:
                error_text = error_text[:160] + "..."
            lines.append(f"- {bill_code}: {error_text}")
    return "\n".join(lines)


def format_self_pickup_problem_upload_reply(result: dict[str, Any]) -> str:
    if result.get("success") is False:
        error_text = str(result.get("error") or "上传失败").strip()
        return f"{SELF_PICKUP_PROBLEM_LABEL}失败：{error_text}"

    payload = result.get("data") if "success" in result else result
    if not isinstance(payload, dict):
        return f"{SELF_PICKUP_PROBLEM_LABEL}：{payload}"
    if payload.get("error"):
        return f"{SELF_PICKUP_PROBLEM_LABEL}失败：{payload['error']}"

    stage = str(payload.get("stage") or "").strip()
    candidate_count = int(payload.get("candidate_count") or 0)
    source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    sheet_title = str(source.get("sheet_title") or source.get("sheet_id") or "").strip()
    destination_site = str(source.get("destination_site") or "邵阳自提部").strip()
    source_summaries = payload.get("source_summaries") if isinstance(payload.get("source_summaries"), list) else []

    def append_source_lines(lines: list[str], *, include_results: bool) -> None:
        if not source_summaries:
            return
        lines.append("来源明细：")
        for summary in source_summaries:
            if not isinstance(summary, dict):
                continue
            name = str(summary.get("source_name") or summary.get("destination_site") or "未知来源").strip()
            count = int(summary.get("candidate_count") or 0)
            if include_results:
                saved = int(summary.get("saved_bills") or 0)
                skipped = int(summary.get("skipped_bills") or 0)
                failed = int(summary.get("failed_bills") or 0)
                uploaded = int(summary.get("uploaded_files_total") or 0)
                lines.append(f"- {name}：候选 {count}，成功 {saved}，跳过 {skipped}，失败 {failed}，截图 {uploaded}")
            else:
                lines.append(f"- {name}：{count} 单")
                candidates = summary.get("candidates") if isinstance(summary.get("candidates"), list) else []
                for item in candidates[:10]:
                    if isinstance(item, dict):
                        lines.append(f"  - {item.get('bill_code')}")
                if count > 10:
                    lines.append(f"  ... 其余 {count - 10} 单已省略")

    if stage == "dry_run":
        candidates = payload.get("candidates") or []
        lines = [f"待上传{SELF_PICKUP_PROBLEM_LABEL}候选 {candidate_count} 单"]
        if sheet_title:
            lines.append(f"来源表：{sheet_title}")
        if not source_summaries:
            lines.append(f"目的站点：{destination_site}")
        if payload.get("screenshot_enabled"):
            lines.append("截图：已启用，可选附加到问题件")
        else:
            lines.append("截图：不上传")
        append_source_lines(lines, include_results=False)
        if not source_summaries:
            preview_count = min(len(candidates), 20)
            for item in candidates[:preview_count]:
                if isinstance(item, dict):
                    lines.append(f"- {item.get('bill_code')}")
            if candidate_count > preview_count:
                lines.append(f"... 其余 {candidate_count - preview_count} 单已省略")
        lines.append("")
        fingerprint = payload.get("preview_fingerprint")
        candidate_codes = [
            item.get("bill_code")
            for item in candidates
            if isinstance(item, dict)
        ]
        preview_can_confirm = (
            0 < candidate_count <= 250
            and candidate_count == len(candidates)
            and all(
                isinstance(code, str)
                and code == code.strip()
                and code
                and len(code) <= 128
                and not any(character.isspace() for character in code)
                for code in candidate_codes
            )
            and len(candidate_codes) == len(set(candidate_codes))
            and isinstance(fingerprint, str)
            and re.fullmatch(r"[0-9a-f]{64}", fingerprint) is not None
        )
        if candidate_count == 0:
            lines.append("当前没有可上传运单，本次不生成确认操作。")
        elif candidate_count > 250:
            lines.append("候选超过单次签名上限，本次不生成确认操作。")
        elif not preview_can_confirm:
            lines.append("预览证据不完整，本次不生成确认操作；请重新发起预览。")
        else:
            lines.append('确认上传全部候选请回复"确认"，放弃请回复"取消"。10 分钟内有效。')
        return "\n".join(lines)

    if stage == "no_candidates" or candidate_count == 0:
        return f"{SELF_PICKUP_PROBLEM_LABEL}：飞书未找到符合条件的单号（{destination_site}）"

    saved = int(payload.get("saved_bills") or 0)
    skipped = int(payload.get("skipped_bills") or 0)
    failed = int(payload.get("failed_bills") or 0)
    uploaded_total = int(payload.get("uploaded_files_total") or 0)
    failed_codes = payload.get("failed_bill_codes") or []
    results = payload.get("results") or []

    lines = [
        f"{SELF_PICKUP_PROBLEM_LABEL}完成",
        f"候选单号：{candidate_count}",
        f"成功上传：{saved}",
        f"跳过：{skipped}",
        f"失败：{failed}",
        f"附加截图文件：{uploaded_total}",
    ]
    if sheet_title:
        lines.append(f"来源表：{sheet_title}")
    append_source_lines(lines, include_results=True)
    skipped_results = [
        row for row in results
        if isinstance(row, dict) and row.get("skipped")
    ]
    if skipped_results:
        head = ", ".join(str(row.get("bill_code") or "?") for row in skipped_results[:10])
        if len(skipped_results) > 10:
            head += f" 等 {len(skipped_results)} 单"
        lines.append(f"跳过单号：{head}")
    if failed_codes:
        head = ", ".join(str(code) for code in failed_codes[:10])
        if len(failed_codes) > 10:
            head += f" 等 {len(failed_codes)} 单"
        lines.append(f"失败单号：{head}")

    failed_results = [
        row for row in results
        if isinstance(row, dict) and not row.get("saved") and not row.get("skipped")
    ]
    if failed_results:
        lines.append("失败原因：")
        for row in failed_results[:5]:
            bill = row.get("bill_code") or "?"
            msg = str(row.get("error") or row.get("message") or "未知错误").strip().replace("\n", " ")
            if len(msg) > 160:
                msg = msg[:160] + "..."
            lines.append(f"- {bill}: {msg}")
        if len(failed_results) > 5:
            lines.append(f"... 其余 {len(failed_results) - 5} 单原因略")
    return "\n".join(lines)


def format_price_reply(result: dict[str, Any]) -> str:
    messages = format_price_reply_messages(result)
    return "\n\n".join(message for message in messages if message)


def format_quote_plugin_messages(result: dict[str, Any]) -> list[str]:
    """Render the three explicit provider outcomes from one plugin Invocation."""
    outcome = result.get("result")
    data = outcome.get("data") if isinstance(outcome, dict) else None
    data = data if isinstance(data, dict) else {}
    messages = []
    for key, title in (("ronghui", "融辉"), ("yunda", "韵达"), ("best", "百世")):
        provider = data.get(key)
        lines = [f"{title}价格"]
        request = data.get("request")
        if key == "ronghui" and isinstance(request, dict) and request.get("volume_defaulted") is True:
            lines.append(f"体积未填写，本次按{request['volume']}立方米计算。")
        elif key == "ronghui" and isinstance(request, dict) and request.get("volume_entered"):
            lines.append(f"体积{request['volume_entered']}立方米按两位小数取{request['volume']}立方米计算。")
        if not isinstance(provider, dict):
            lines.append("无数据：本次查询未返回该平台的有效结果，请在后台查看执行结果。")
        elif provider.get("status") != "success":
            lines.append("报价失败：" + str(provider.get("error") or "本次查询无有效报价。"))
        else:
            quotes = provider.get("quotes")
            valid_quotes = []
            for quote in quotes if isinstance(quotes, list) else []:
                if not isinstance(quote, dict) or not str(quote.get("label") or "").strip():
                    continue
                try:
                    amount = Decimal(str(quote.get("amount")))
                except (InvalidOperation, ValueError):
                    continue
                if amount.is_finite() and amount >= 0:
                    valid_quotes.append(f"{quote['label']}：{quote['amount']}元")
            lines.extend(valid_quotes or ["无数据：本次查询未返回有效报价金额。"])
        if isinstance(provider, dict):
            details = provider.get("details")
            if isinstance(details, list):
                lines.extend(detail for detail in details if isinstance(detail, str) and detail.strip())
            warnings = provider.get("warnings")
            if isinstance(warnings, list):
                lines.extend(f"提醒：{warning}" for warning in warnings if isinstance(warning, str) and warning.strip())
        messages.append("\n".join(lines))
    return messages


def format_price_reply_messages(result: dict[str, Any]) -> list[str]:
    if not result.get("success", False):
        error_text = str(result.get("error") or "报价失败").strip()
        return [f"报价失败：{error_text}"]

    payload = result.get("data")
    if not isinstance(payload, dict):
        return [f"报价结果：{payload}"]
    if payload.get("error"):
        return [f"报价失败：{payload['error']}"]
    if payload.get("网点不可达"):
        return ["报价失败：网点不可达"]

    if isinstance(payload.get("ronghui"), dict) or isinstance(payload.get("yunda"), dict):
        messages: list[str] = []
        ronghui_payload = payload.get("ronghui")
        if isinstance(ronghui_payload, dict):
            messages.append(_format_ronghui_price_payload(ronghui_payload, title="融辉价格"))
        else:
            messages.append(_format_ronghui_price_payload(payload))

        yunda_payload = payload.get("yunda")
        if isinstance(yunda_payload, dict):
            messages.append(_format_yunda_price_payload(yunda_payload, title="韵达价格"))
        return [message for message in messages if message]

    return [_format_ronghui_price_payload(payload)]


def _format_ronghui_price_payload(payload: dict[str, Any], *, title: str = "") -> str:
    if _is_provider_unavailable(payload):
        return _format_provider_unavailable("融辉", title=title)
    if _is_provider_failure(payload):
        return _format_provider_failure("融辉", payload, title=title)

    lines: list[str] = []
    if title:
        lines.append(title)
    if payload.get("目的网点"):
        lines.append(f"目的网点：{payload['目的网点']}")

    for key in _pickup_price_order():
        if payload.get(key) not in (None, "", "/"):
            lines.append(f"{key}：{payload[key]}")

    for key in _dispatch_price_order():
        if payload.get(key) not in (None, "", "/"):
            lines.append(f"{key}：{payload[key]}")

    for key in _price_meta_order():
        if payload.get(key) not in (None, "", "/"):
            lines.append(f"{key}：{payload[key]}")

    return "\n".join(lines)


def _format_yunda_price_payload(payload: dict[str, Any], *, title: str = "") -> str:
    if _is_provider_unavailable(payload):
        return _format_provider_unavailable("韵达", title=title)
    if _is_provider_failure(payload):
        return _format_provider_failure("韵达", payload, title=title)

    lines: list[str] = []
    if title:
        lines.append(title)
    for key in (
        "目的网点",
        "韵达自提",
        "韵达派送",
        "是否派送",
        "首发分拨",
        "结算重量",
        "查询电话",
        "客服电话",
        "业务电话",
        "经理电话",
        "门店地址",
        "派送范围",
        "特殊区域",
        "特殊区域加收",
        "特殊区域提醒",
        "派送说明",
    ):
        if payload.get(key) not in (None, "", "/"):
            lines.append(f"{key}：{payload[key]}")
    if lines:
        return "\n".join(lines)
    return f"韵达报价结果：{payload}"


def _is_provider_unavailable(payload: dict[str, Any]) -> bool:
    return bool(payload.get("unavailable") or payload.get("不可到达") or payload.get("网点不可达"))


def _is_provider_failure(payload: dict[str, Any]) -> bool:
    return bool(payload.get("error"))


def _format_provider_unavailable(provider: str, *, title: str = "") -> str:
    lines: list[str] = []
    if title:
        lines.append(title)
    lines.append(f"{provider}不可到达")
    return "\n".join(lines)


def _format_provider_failure(provider: str, payload: dict[str, Any], *, title: str = "") -> str:
    lines: list[str] = []
    if title:
        lines.append(title)
    error_text = str(payload.get("error") or "报价失败").strip()
    lines.append(f"{provider}报价失败：{error_text}")
    return "\n".join(lines)


def _format_generic_reply(result: dict[str, Any]) -> str:
    if not result.get("success", False):
        return str(result.get("error") or "执行失败").strip()
    return "执行完成"


_BUSINESS_FINANCE_AMOUNT_RE = re.compile(r"^-?\d+\.\d{2}$")
_BUSINESS_FINANCE_FAILURE_REPLIES = MappingProxyType(
    {
        "BUSINESS_QUERY_INVALID": "财务查询日期或来源不合法，请提供明确的日期或日期范围。",
        "INVALID_TOOL_ARGUMENTS": "财务查询日期或来源不合法，请提供明确的日期或日期范围。",
        "BUSINESS_QUERY_SOURCE_DISABLED": "该财务来源尚未启用，当前不能查询。",
        "BUSINESS_QUERY_DATA_INCOMPLETE": "财务数据尚未完整同步到所选结束日期，暂不提供金额。",
        "BUSINESS_QUERY_DATA_UNVERIFIED": "财务数据校验未通过，暂不提供金额。",
        "BUSINESS_QUERY_RECONCILIATION_FAILED": "财务数据对账未通过，暂不提供金额。",
        "BUSINESS_QUERY_CONTRACT_INVALID": "财务查询结果校验失败，暂不提供金额。",
        "BUSINESS_QUERY_UNAVAILABLE": "财务查询服务当前不可用，请稍后重试。",
        "CONTROL_PLANE_UNAVAILABLE": "财务查询服务当前不可用，请稍后重试。",
    }
)


def _business_finance_error_code(result: dict[str, Any]) -> str:
    code = str(result.get("error_code") or "").strip()
    if code:
        return code
    tool_result = result.get("tool_result")
    if isinstance(tool_result, dict):
        error = tool_result.get("error")
        if isinstance(error, dict):
            return str(error.get("code") or "").strip()
    return ""


def _validated_business_finance_payload(result: dict[str, Any]) -> dict[str, Any] | None:
    payload = result.get("data")
    if not isinstance(payload, dict) or payload.get("query_type") != "ledger_summary":
        return None
    period = payload.get("period")
    summary = payload.get("summary")
    count = payload.get("voucher_count")
    warnings = payload.get("warnings")
    closed = payload.get("closed_through")
    if (
        payload.get("availability") not in {"DATA", "NO_DATA"}
        or not isinstance(period, dict)
        or not isinstance(summary, dict)
        or type(count) is not int
        or count < 0
        or not isinstance(warnings, list)
        or any(not isinstance(item, str) for item in warnings)
        or (closed is not None and not (isinstance(closed, str) and re.fullmatch(r"\d{4}-\d{2}", closed)))
    ):
        return None
    try:
        start = dt.date.fromisoformat(period.get("start_date"))
        end = dt.date.fromisoformat(period.get("end_date"))
    except (TypeError, ValueError):
        return None
    if start > end or period["start_date"] != start.isoformat() or period["end_date"] != end.isoformat():
        return None
    if payload["availability"] == "NO_DATA":
        return payload if not summary and count == 0 else None
    fields = {"revenue", "cost", "expense", "other_income", "profit"}
    if (set(summary) != fields or count == 0
            or any(not isinstance(summary[f], str) or not _BUSINESS_FINANCE_AMOUNT_RE.fullmatch(summary[f]) for f in fields)):
        return None
    return payload


def format_business_finance_reply(result: dict[str, Any]) -> str:
    """Render only validated ledger amounts; never echo model or exception text."""

    if not isinstance(result, dict) or not result.get("success", False):
        code = _business_finance_error_code(result if isinstance(result, dict) else {})
        if code == "PERMISSION_DENIED":
            return "当前身份没有该查询权限，请在后台检查绑定的身份。"
        if code == "PRIVATE_CHAT_ONLY":
            return "财务数据只在私聊中回答，请私聊机器人查询。"
        return _BUSINESS_FINANCE_FAILURE_REPLIES.get(
            code,
            "财务查询失败，暂不提供金额，请稍后重试。",
        )
    payload = _validated_business_finance_payload(result)
    if payload is None:
        return "财务查询结果校验失败，暂不提供金额。"
    period = payload["period"]
    title_period = period["start_date"]
    if period["end_date"] != period["start_date"]:
        title_period = f"{period['start_date']} 至 {period['end_date']}"
    lines = [f"财务汇总（{title_period}，总账口径）"]
    if payload["availability"] == "NO_DATA":
        lines.append("该期间总账没有凭证。")
    else:
        summary = payload["summary"]
        lines.extend((
            f"营业收入：¥{summary['revenue']}",
            f"营业成本：¥{summary['cost']}",
            f"期间费用：¥{summary['expense']}",
        ))
        if summary["other_income"] != "0.00":
            lines.append(f"其他损益：¥{summary['other_income']}")
        lines.append(f"利润：¥{summary['profit']}")
        lines.append(f"凭证：{payload['voucher_count']} 张")
    lines.append(f"已封账至：{payload['closed_through'] or '尚未封账'}")
    for warning in payload["warnings"]:
        lines.append(f"提示：{warning}")
    return "\n".join(lines)


def _validated_automation_operations_payload(result: dict[str, Any]) -> dict[str, Any] | None:
    payload = result.get("data")
    if not isinstance(payload, dict) or payload.get("query_type") != "automation_operations":
        return None
    period = payload.get("period")
    invocations = payload.get("invocations")
    if not isinstance(period, dict) or not isinstance(invocations, dict):
        return None
    total = invocations.get("total")
    if isinstance(total, bool) or not isinstance(total, int):
        return None
    rate = invocations.get("success_rate")
    if rate is not None and (
        not isinstance(rate, dict)
        or any(type(rate.get(field)) is not int for field in ("completed_invocations", "terminal_invocations"))
    ):
        return None
    try:
        start = dt.date.fromisoformat(period.get("start_date"))
        end = dt.date.fromisoformat(period.get("end_date"))
        if start > end:
            return None
        normalized = AutomationOperationsQueryService.validated_result(
            {
                "invocation_status_counts": invocations.get("status_counts"),
                "freshness": payload.get("freshness"),
            },
            start_date=start,
            end_date=end,
        )
    except (TypeError, ValueError, BusinessQueryError):
        return None
    return normalized if normalized == payload else None


def format_automation_operations_reply(result: dict[str, Any]) -> str:
    if not isinstance(result, dict) or not result.get("success", False):
        return "经营运行数据查询失败，暂不提供状态统计。"
    payload = _validated_automation_operations_payload(result)
    if payload is None:
        return "经营运行数据结果校验失败，暂不提供状态统计。"
    period = payload["period"]
    title = period["start_date"] if period["start_date"] == period["end_date"] else f"{period['start_date']} 至 {period['end_date']}"
    lines = [f"自动化运行情况（{title}）"]
    if payload["availability"] == "NO_DATA":
        return "\n".join(lines + ["该期间没有当前调用的执行记录。"])
    invocations = payload["invocations"]
    labels = {
        "STARTING": "启动中", "RUNNING": "执行中", "CANCELLING": "取消中",
        "COMPLETED": "完成", "FAILED": "失败", "CANCELLED": "取消",
        "WRITE_OUTCOME_UNKNOWN": "写入结果未确认",
    }
    detail = "、".join(f"{labels[status]} {count}" for status, count in sorted(invocations["status_counts"].items()))
    lines.append(f"执行：{invocations['total']} 次（{detail}）")
    rate = invocations["success_rate"]
    if rate is None:
        lines.append("终态成功率：暂无终态执行，无法计算。")
    else:
        lines.append(f"终态成功率：{rate['value']}（完成 {rate['completed_invocations']} / 终态 {rate['terminal_invocations']}）")
    freshness = payload["freshness"]
    lines.append(f"最近开始执行：{freshness['latest_invocation_started_at']}")
    lines.append(f"最近状态更新：{freshness['latest_invocation_updated_at']}")
    return "\n".join(lines)


def format_business_operations_summary_reply(finance_result: dict[str, Any], operations_result: dict[str, Any]) -> str:
    """Compose two verified read results without inventing customer or anomaly metrics."""

    return "\n".join(
        (
            "经营摘要",
            format_business_finance_reply(finance_result),
            format_automation_operations_reply(operations_result),
            "客户收入维度：当前没有可信口径，无法提供。",
            "异常历史：当前没有可信历史数据，无法提供。",
        )
    )


def _pickup_price_order() -> tuple[str, ...]:
    return (
        "精准零担",
        "融速达",
        "融安达",
        "融惠达",
    )


def _dispatch_price_order() -> tuple[str, ...]:
    return (
        "精准零担(派送)",
        "融速达(派送)",
        "融安达(派送)",
        "融惠达(派送)",
    )


def _price_meta_order() -> tuple[str, ...]:
    return (
        "查询电话",
        "经理电话",
        "门店地址",
        "派送范围",
        "特殊区域",
        "到件时效",
        "不派送范围",
        "超远乡镇",
        "超远乡镇详情",
    )
