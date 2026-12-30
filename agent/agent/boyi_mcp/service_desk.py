"""Review service categories. Express one tightly scoped request per native write."""
from __future__ import annotations

from agent.boyi_mcp import ToolProblem, after_sales as service, desk, queries, service_ack as ack, service_pickup as pickup
from agent.boyi_mcp.service_categories import CATEGORY_TO_TOOL
from agent.boyi_mcp.service_read_specs import _DAY, _PAGE
from agent.tms_runtime.direct_execution import call_blocking
from shared.automation_project_authorization import canonical_sha256
from shared.automatic_service_rules import financial_text
from shared.identity_permissions import AGENT, CONSOLE

DAY = "review_service_day"
NAMES = frozenset({DAY, ack.ACK, ack.STATUS, pickup.ACCEPT, pickup.STATUS})
DEPENDENCIES = {
    DAY: {service.CASES, service.WORK, service.EXCEPTIONS},
    ack.ACK: {DAY, ack.STATUS},
    ack.STATUS: {service.WORK},
    pickup.ACCEPT: {DAY, pickup.STATUS},
    pickup.STATUS: {service.EXCEPTIONS},
}
_REF = {"type": "string", "minLength": 64, "maxLength": 64, "pattern": "^[0-9a-f]{64}$"}
TOOLS = [
    queries._tool(DAY, "逐类核对融辉、韵达指定日期客服待办。返回疑似资金事项、人工复核项和可核对的催派工单和待接单。"
                  "每次读取一个原列表页，按 has_more_source_pages 继续。仅最新三日动态，投诉按原站登记或处理日期。"
                  "单页没有记录不代表整天没有待办。",
                  day=_DAY, page=_PAGE,
                  category={"type": "string", "enum": sorted(set().union(*CATEGORY_TO_TOOL.values()))}),
    queries._tool(ack.STATUS, "按原始 ticket_ref 查询本系统是否已核验普通催派响应，不写入原平台。", ticket_ref=_REF),
    queries._tool(ack.ACK, "仅限本日融辉未响应的普通催派咨询，核对责任网点、正文、时效和处理记录，"
                  "固定回复“已收到催派诉求，将核实派送进度。”只响应一次，不完结、转单、赔付或发送外部通知。"
                  "如未取得回执，按原 ticket_ref 查询，禁止重试。",
                  day=_DAY, page=_PAGE, ticket_ref=_REF, review_ref=_REF),
]
for spec in TOOLS[1:]:
    spec["inputSchema"]["properties"]["platform"]["enum"] = ["ronghui"]
TOOLS.extend([
    queries._tool(pickup.STATUS, "按 ticket_ref 查询本客户端接单回执。结果不明时查原站，禁止再次接单。", ticket_ref=_REF),
    queries._tool(pickup.ACCEPT, "只接一张本日待接的融辉订单或韵达调拨件。原站信息变化、可能加收或资金不明时停止。"
                  "不创建运单、不定价、不向外发通知。按 review_service_day 返回的两个引用和原页码提交。",
                  day=_DAY, page=_PAGE, ticket_ref=_REF, review_ref=_REF),
])

def allowed(name, access, station):
    if not (access and access.active and access.person_id and station.connection_factory
            and name in NAMES and all(service.allowed(access, tool) for tool in DEPENDENCIES[DAY])):
        return False
    if name == DAY:
        return True
    if not getattr(station.invocations, "repository", None):
        return False
    return (name in {ack.STATUS, pickup.STATUS} or (
        access.for_channel(AGENT).agent_level("customer_service") == "direct"
        and access.for_channel(AGENT).agent_level("plugins.execute") == "direct"
        and access.for_channel(CONSOLE).allows("customer_service:operate")))


def _risk(row, category, candidate):
    text = "\n".join(str(row.get(k) or "") for k in ("title", "content", "status_label"))
    if (financial_text(text) or category == "arbitrations" or category in pickup.CATEGORIES.values()
            and (row.get("pickup_review") or {}).get("state") == "money"):
        return "money"
    return "ordinary" if candidate is not None else "unknown"


async def _page(args, station, live, access):
    carrier, category = args["platform"], args["category"]
    tool = CATEGORY_TO_TOOL.get(carrier, {}).get(category)
    if tool is None:
        raise ToolProblem("该平台不包含指定的客服待办类别。")
    params = dict(platform=carrier, category=category, date_from=args["day"], date_to=args["day"],
                  page=args.get("page", 1))
    service._validate(tool, params)
    accounts = []
    is_pickup = pickup.CATEGORIES.get(carrier) == category
    if is_pickup or carrier == "ronghui" and category == "work_response":
        accounts = await call_blocking(service._accounts, station.connection_factory, carrier, timeout_sec=8)
    pending = {}

    def project(row, item):
        candidate = pickup.eligible(row, carrier, accounts) if is_pickup else ack.eligible(row, accounts) if accounts else None
        risk = _risk(row, category, candidate)
        summary = {**item, "risk": risk, "ready": False}
        if candidate and risk == "ordinary":
            if candidate.ticket in pending:
                raise ToolProblem("同页存在重复工单，已停止处理。")
            pending[candidate.ticket] = candidate
            summary.update(ticket_ref=candidate.ticket, review_ref=candidate.review, ready=True)
            if not is_pickup:
                summary["deadline"] = candidate.deadline
        return summary

    source = await service.execute(tool, params, access=access, connection_factory=station.connection_factory,
                                   principal=live.principal, business=live.case_business, project_item=project)
    items = source["items"]
    suggestions = await desk.decisions(station.plugins, [
        {"kind": "service", "platform": carrier, "category": category, "risk": row["risk"], "ready": row["ready"]}
        for row in items])
    for item, action in zip(items, suggestions):
        item["next"] = desk.restrict_next("service", item, action)
    return {"status": "read", "executed": False, "day": args["day"], "platform": carrier, "category": category,
            "page": params["page"], "source_total": source["source_total"], "returned": len(items),
            "has_more_source_pages": source["has_more_source_pages"], "complete": source["complete"],
            "page_digest": canonical_sha256(items), "items": items}, pending


async def execute(name, args, station, live):
    if (name not in NAMES or args["platform"] not in {"ronghui", "yunda"}
            or name in {ack.ACK, ack.STATUS} and args["platform"] != "ronghui"):
        raise ToolProblem("暂未提供此客服操作。")
    access = await desk.access_for(name, station, live)
    if name == DAY:
        result, _ = await _page(args, station, live, access)
        await desk.access_for(name, station, live)
        return result
    platform = args["platform"]
    is_pickup = name in {pickup.ACCEPT, pickup.STATUS}
    module = pickup if is_pickup else ack
    action = module.ACTION
    target = {"platform": platform, "ticket_ref": args["ticket_ref"]}
    if name == action.tool:
        target["day"] = args["day"]
    existing = await action.inspect(platform, args["ticket_ref"], station)
    if name == module.STATUS or existing["status"] != "not_requested":
        await desk.access_for(name, station, live)
        return {**target, **existing}
    if args["day"] != service.monitoring_window.today().isoformat():
        return {**target, **action.outcome("blocked")}
    category = pickup.CATEGORIES[platform] if is_pickup else "work_response"
    expected = "accept_pickup" if is_pickup else "acknowledge"
    page, candidates = await _page({**args, "category": category}, station, live, access)
    task = candidates.get(target["ticket_ref"])
    if not task or task.review != args["review_ref"] or not any(
            row.get("ticket_ref") == task.ticket and row.get("next") == expected
            and row.get("ready") is True for row in page["items"]):
        return {**target, **action.outcome("blocked")}
    return {**target, **await action.submit(task, station, live, module.send_native)}
