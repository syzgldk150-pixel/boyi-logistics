"""Public tool schemas shared with the desktop. No server database dependencies."""
from agent.boyi_mcp import queries
from agent.boyi_mcp.service_categories import CASES, EXCEPTIONS, WORK, _CATEGORIES

PROBLEMS = "query_service_problems"
DETAIL = "inspect_service_problem"
_DIRECTIONS = {
    "ronghui": {"published_to_me": "received", "my_published": "registered"},
    "yunda": {"published_to_me": "query", "my_published": "published"},
}
_DAY = {"type": "string", "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "maxLength": 10}
_NUMBER = {"type": "string", "pattern": "^[A-Za-z0-9]+$", "maxLength": 40}
_PAGE = {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1}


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
