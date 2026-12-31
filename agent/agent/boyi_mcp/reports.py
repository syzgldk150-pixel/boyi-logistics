"""Expose only typed original-report operations for a separately granted administrator."""
from __future__ import annotations

from uuid import uuid4

from agent.boyi_mcp import ToolProblem
from shared.identity_permissions import AGENT, CONSOLE, SUPER_ADMIN, chat_scope
from shared.platform_reports import (
    ACCOUNTS, BEST_PROBLEM_RECEIVED, BEST_PROBLEM_REPORTED, COMMON, FILTERS, LABELS, OPERATION, checked, validated_result,
)

# Received and reported are separate read views even when a menu uses a verb like “发布”.
PROBLEM_REPORTS = {
    "ronghui": ("收到问题件查询", "登记问题件查询"),
    "yunda": ("问题件查询", "问题件发布"),
    "best": (BEST_PROBLEM_RECEIVED, BEST_PROBLEM_REPORTED),
}

LIST = "list_platform_reports"
QUERY = "query_platform_report"
NAMES = frozenset({LIST, QUERY})
TOOLS = (
    {"name": LIST, "description": "读取指定账号此刻的原站菜单与已核对的查询清单，含日期口径、单号条件、目的地区要求和页签。仅限授权的超级管理员。",
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": COMMON, "required": list(COMMON)}},
    {"name": QUERY, "description": (
        "按 list_platform_reports 的精确报表名查询一个业务账号。指定账号查轨迹请用快件跟踪或快件跟踪查询，传完整 waybill_no。日期成对填写，"
        "百世路由查询须传 destination，按目的省/市/区县全名和单日查星期路由计划。"
        "支持日期的报表默认北京时间今天。按返回的原站总条数翻页。遵循 scope_note 的网点范围，跨网点目录不能相加。只读，不打开会标已读的详情，不处理业务。"),
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": {**COMMON, **FILTERS},
                     "required": [*COMMON, "report"]}},
)


def restrict_schema(schema, platforms):
    if "report" in schema["properties"]:
        directions = "，".join(f"{LABELS[p]}用“{received}”和“{reported}”"
                              for p, (received, reported) in PROBLEM_REPORTS.items() if p in platforms)
        schema["properties"]["report"]["description"] += (
            f"查询收到和登记的问题件时，按此顺序选报表，{directions}。如方向不明确请先询问。仅查既有记录。")
    accounts = [(key, LABELS[p] + " " + label) for p in ACCOUNTS if p in platforms for key, label in ACCOUNTS[p]]
    schema["properties"]["account_id"] = {"type": "string", "enum": [k for k, _ in accounts],
        "description": "、".join(f"{label}={key}" for key, label in accounts)}


def allowed(access):
    if not access or not access.active or not access.person_id:
        return False
    with chat_scope("private"):
        return (access.for_channel(CONSOLE).allows(SUPER_ADMIN)
                and access.for_channel(AGENT).allows("business.query"))


def permitted(params, tools):
    try:
        query = checked(params)
    except ValueError:
        return False
    return (LIST if query["action"] == "list" else QUERY) in tools


def result(params, envelope):
    try:
        return validated_result(params, envelope)
    except ValueError as error:
        raise ToolProblem(str(error)) from None


def failure(exc):
    return ToolProblem({
        "REPORT_NOT_ALLOWED": "该账号没有此报表权限，或名称不匹配，请先查询账号报表清单。",
        "REPORT_SNAPSHOT_LIMIT": "该报表原站分页不稳定，单次超过 500 条，请缩小查询范围。",
        "PAGE_OUT_OF_BOUNDS": "所选页码超出本次查询结果。",
        "AUTH_REQUIRED": "该账号登录已失效，请在业务账号页核对。",
        "DESTINATION_UNRESOLVED": "原站未能唯一匹配已启用的目的省市区，请核对行政区全名。",
        "PLATFORM_PAGE_CHANGED": "原站页面或查询条件发生变化，请重新核对。",
        "PLATFORM_REJECTED": "原站拒绝本次查询，请核对报表权限和查询条件。",
        "PLATFORM_DATA_INVALID": "原站表格或分页数据不完整，无法核对结果。",
        "ACCOUNT_PLATFORM_MISMATCH": "查询期间账号绑定不一致，未返回结果。",
        "INVALID_BUSINESS_INPUT": "该报表不支持指定条件，请按清单提供日期和单号。",
    }.get(getattr(exc, "code", None), "原站查询未完成，请稍后核对。"))


async def execute(name, arguments, live):
    if name not in NAMES or not isinstance(arguments, dict) or "action" in arguments:
        raise ToolProblem("不支持的报表请求。")
    try:
        params = checked({**arguments, "action": "list" if name == LIST else "query"})
    except ValueError as error:
        raise ToolProblem(str(error)) from None
    if not allowed(await live.refresh_access()):
        raise ToolProblem("授权已变化，未查询原站。")
    try:
        envelope = await live.reports.invoke(OPERATION, params, principal=live.principal,
                                             request_id=str(uuid4()), timeout_sec=60)
    except Exception as exc:
        raise failure(exc) from None
    if not allowed(await live.refresh_access()):
        raise ToolProblem("授权已变化，未返回查询结果。")
    return result(params, envelope)
