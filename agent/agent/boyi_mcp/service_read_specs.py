"""Public tool schemas shared with the desktop. No server database dependencies."""
from datetime import datetime
import re

from agent.boyi_mcp import queries, reports
from agent.boyi_mcp.service_categories import CASES, EXCEPTIONS, WORK, _CATEGORIES

PROBLEMS = "query_service_problems"
DETAIL = "inspect_service_problem"
PROBLEM_TOOLS = frozenset({PROBLEMS, DETAIL})
_DIRECTIONS = {
    "ronghui": {"published_to_me": "received", "my_published": "registered"},
    "yunda": {"published_to_me": "query", "my_published": "published"},
}
_DAY = {"type": "string", "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "maxLength": 10}
_NUMBER = {"type": "string", "pattern": "^[A-Za-z0-9]+$", "maxLength": 40}
_PAGE = {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1}


PAGE_SIZE = 20
_STATES = frozenset("""
未回复 已回复 待回复 未处理 已处理 处理中 待处理 待响应 待责任方响应 待责任方处理 已响应 已完成 已完结
未完结 已结束 未结束 超时未完结 超时已完结 无需处理 待接单 待揽收 未揽收 已接单 未接单 待审核 已审核
审核通过 审核不通过 已撤销 已撤回 已驳回 已退单 已受理 未受理 中心不受理 结算审核通过 结算审核不通过
未接单待处理 已接单未处理 已处理未申诉 已申诉待处理 申诉已处理待审核 已处理待审核 已申报 未申报
""".split())


def problem_state(value):
    if isinstance(value, str) and (value in _STATES or re.fullmatch("[0-9]{1,3}", value)):
        return value
    # The Ronghui list joins the two state labels, never expose arbitrary supplier text.
    if isinstance(value, str) and len(value) <= 48:
        parts = value.split("；")
        if len(parts) <= 2 and all(part[:2] in ("投诉", "仲裁") and part[2:] in _STATES for part in parts):
            return value
    return None


def valid_timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?)?", value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def validate_problem_result(name, args, data):
    """The workstation may display counts only for the selected account, bill and original reference."""
    scope = {k: args[k] for k in ("account_id", "platform", "direction", "date_from", "date_to")}
    scope.update(waybill_no=args["waybill_no"].upper(), status="read")
    if (name not in PROBLEM_TOOLS or data.get("executed") is not False
            or any(data.get(key) != value for key, value in scope.items())
            or args["platform"] not in _DIRECTIONS
            or args["account_id"] not in dict(reports.ACCOUNTS[args["platform"]])):
        raise ValueError("未核实问题件账号或查询范围。")
    fields = {"problem_ref", "registered_at", "state"}
    common = set(scope) | {"executed"}
    if name == PROBLEMS:
        items = data.get("items")
        if (set(data) != common | {"complete", "returned", "items"} or data["complete"] is not True
                or not isinstance(items, list) or type(data["returned"]) is not int
                or not len(items) == data["returned"] <= PAGE_SIZE):
            raise ValueError("问题件数量或查询完整性不符。")
    else:
        count = "listed_image_count" if args["platform"] == "ronghui" else "reply_count"
        if (set(data) != common | fields | {count} or data["problem_ref"] != args["problem_ref"]
                or type(data[count]) is not int or data[count] < 0):
            raise ValueError("未核实问题件引用或详情计数。")
        items = [{key: data[key] for key in fields}]
    seen = set()
    for item in items:
        if (not isinstance(item, dict) or set(item) != fields
                or not isinstance(item["problem_ref"], str) or not re.fullmatch("[a-f0-9]{64}", item["problem_ref"])
                or item["problem_ref"] in seen or not valid_timestamp(item["registered_at"])
                or not args["date_from"] <= item["registered_at"][:10] <= args["date_to"]
                or problem_state(item["state"]) != item["state"]):
            raise ValueError("问题件记录与请求不符。")
        seen.add(item["problem_ref"])


def restrict_problem_scope(schema, platforms):
    """Only a grant that also includes the original reports can name an individual business account."""
    reports.restrict_schema(schema, set(_DIRECTIONS).intersection(platforms))
    schema["properties"]["account_id"]["description"] += (
        "。仅限后台已配置的客服账号。每次必须选一个，不能轮询其他账号。详情使用原查询的账号、方向、日期和单号。"
        "韵达 my_published 仅查发布页，不等于综合查询中的我发布记录。")
    schema["required"].append("account_id")


def _tool(name, description):
    props = {"platform": {"type": "string", "enum": list(_DIRECTIONS)}, "date_from": _DAY, "date_to": _DAY}
    required = list(props)
    if name in _CATEGORIES:
        choices = sorted({key for values in _CATEGORIES[name].values() for key in values})
        props.update(category={"type": "string", "enum": choices}, page=_PAGE)
        required.append("category")
        if name == CASES:
            props["waybill_no"] = _NUMBER
    else:
        props.update(waybill_no=_NUMBER, direction={"type": "string", "enum": ["published_to_me", "my_published"]})
        required += ["waybill_no", "direction"]
        if name == DETAIL:
            props["problem_ref"] = {"type": "string", "pattern": "^[0-9a-f]{64}$", "maxLength": 64}
            required.append("problem_ref")
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": props, "required": required, "additionalProperties": False,
    }}


TOOLS = [
    _tool(PROBLEMS, "按明确运单号和方向查已配置客服账号的问题件。日期首尾含在内最多 7 天，只返回脱敏状态及问题件引用。"),
    _tool(DETAIL, "用同平台、日期、单号、方向和问题件引用重新核对，仅查融辉附件数量或韵达回复条数，不标已读。"),
    _tool(CASES, "查未完结投诉、申诉或仲裁。融辉 complaints_against、complaints_filed、appeals，韵达 arbitrations。"
          "按原平台登记或处理日期筛选，最多 7 天，可指定完整单号。每页 20 条脱敏摘要。"
          "occurred_at 是最新动态，可能晚于所选日期。"),
    _tool(WORK, "按最新动态日期查近 3 天待办。融辉 work_response、work_processing，韵达 work_orders、work_order_replies。"
          "每次读取原列表一页后按日期筛选，返回至多 20 条，不接单或回复。"),
    _tool(EXCEPTIONS, "按最新动态日期查近 3 天未处理异常。两平台 problems，融辉 pickups、orders，韵达 transfers。"
          "每次读取原列表一页后按日期筛选，返回至多 20 条，不处理或接单。"),
]

SITE_NAME = "query_carrier_sites"
SITE_PLATFORMS = ("ronghui", "yunda")
SITE_TOOL = queries._tool(SITE_NAME, "在融辉或韵达的原站网点候选列表按名称或编号查网点，每账号最多 20 个。"
                     "合并相同网点，不自动选站。没有可核实的总数或超过一页时范围不完整。"
                     "三平台按详细地址匹配用 request_route_quotes。",
                     keyword={"type": "string", "minLength": 1, "maxLength": 30})
SITE_TOOL["inputSchema"]["properties"]["platform"]["enum"] = list(SITE_PLATFORMS)
