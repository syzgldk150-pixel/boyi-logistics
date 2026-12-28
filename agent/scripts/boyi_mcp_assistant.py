"""Transport workflows for a trusted MCP client. No credential or browser tool forwarding."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from uuid import uuid4

from jsonschema import Draft202012Validator
from mcp import types
from mcp.server.lowlevel import Server
from mcp.shared.memory import create_connected_server_and_client_session

from agent.boyi_mcp.server import build_server
from scripts import boyi_mcp_daily as daily, boyi_mcp_intake as intake, boyi_mcp_local as local
from scripts import boyi_mcp_orders as orders, boyi_mcp_outcomes as outcomes, boyi_mcp_reports as reports
from scripts import boyi_mcp_page_checks as page_checks
from scripts.boyi_mcp_day_sources import Client

REVIEW = "review_transport_day"
PROCESS = "process_transport_day"
REPORT = "get_transport_report"
CHECK = "check_transport_result"
PREPARE = "prepare_customer_orders"
FORM = "review_customer_form"
FOLLOW = "follow_after_issue"
BEST = "check_best_after_issue"
_ID = {"type": "string", "minLength": 36, "maxLength": 36,
       "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"}
_TEXT = intake.TOOL["inputSchema"]["properties"]["message"]
_BILL = {"type": "string", "minLength": 4, "maxLength": 40, "pattern": "^[a-zA-Z0-9]+$"}
_PLATFORM = {"type": "string", "enum": sorted(orders.PLATFORMS)}
_DAY = {
    "day": {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "maxLength": 10},
    "platforms": {"type": "array", "items": _PLATFORM, "minItems": 1, "maxItems": 3, "uniqueItems": True},
    "best_numbers": {"type": "array", "maxItems": 200, "items": _BILL, "uniqueItems": True},
}
_SCOPES = {"orders": "follow_transport_order", "delivery": "process_delivery_case",
           "service": "acknowledge_service_work_order", "dispatch": "process_dispatch_scan",
           "pickups": "accept_pickup_order", "driver_print": "process_driver_print_job"}


def _object(properties, *required):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def _tool(name, description, schema, *, write=False):
    return types.Tool(name=name, description=description, inputSchema=schema, annotations=types.ToolAnnotations(
        readOnlyHint=not write, destructiveHint=write, idempotentHint=not write, openWorldHint=True))


def _catalog(client, chrome):
    """Use current server declarations. Missing tools never imply simulated success."""
    def platforms(name, write=False):
        return sorted(p for p in orders.PLATFORMS if client.supports(name, p, write=write))

    if any(platforms(name) for name in ("review_shipping_day", "list_transport_orders", "review_delivery_day",
                                        "review_service_day", "query_tracking", "preview_dispatch_scan")):
        yield _tool(REVIEW, "只读检查近三天中指定一天的寄件、派件、客服、扫描和回单。百世按录单日归集主单，并可补查已知主单轨迹。"
                    "返回待复核事项和各来源覆盖范围。不会提交。", _object(_DAY, "day", "platforms"))
        yield _tool(REPORT, "读取本次会话内 15 分钟有效的巡检清单。manual 全部待复核，money 涉及资金或金额缺失，"
                    "verification 待查原结果，todo 待办及本次未执行，all 全部事项。翻页使用 next_offset。", _object({
                        "report_id": _ID, "section": {"type": "string", "enum": list(reports.SECTIONS)},
                        "offset": {"type": "integer", "minimum": 0, "maximum": reports.MAX_ROWS},
                    }, "report_id"))
        permitted = [key for key, name in _SCOPES.items() if platforms(name, write=True)
                     and (key != "driver_print" or (client.supports("review_delivery_day", "ronghui")
                                                   and client.supports("inspect_driver_print_job", "ronghui")))]
        if permitted:
            actions = {"type": "array", "items": {"type": "string", "enum": permitted},
                       "minItems": 1, "maxItems": len(permitted), "uniqueItems": True}
            yield _tool(PROCESS, "按明确授权的今日范围执行并核验。orders 跟进已登记订单及符合条件的融辉客户联首打，"
                        "driver_print 仅处理融辉司机已申请的签收联首打，delivery 凭证签收归档，"
                        "service 仅指定融辉催派应答，dispatch 融辉发件扫描，"
                        "pickups 只接受本日可核实且不含资金事项的融辉订单或韵达调拨件。"
                        "禁止补打、资金操作和正式开单。结果不明时查原记录。",
                        _object({**_DAY, "actions": actions}, "day", "platforms", "actions"), write=True)
    if chrome:
        for name, description, schema in page_checks.catalog(client):
            yield _tool(name, description, schema)
    history = outcomes.available(client)
    if history:
        fields = {"platform": _PLATFORM, "kind": {"type": "string", "enum": sorted(history)}}
        conditions = []
        for kind, permitted in history.items():
            _, field = outcomes.LOOKUP[kind]
            fields[field] = {"ticket_ref": {"type": "string", "pattern": "^[a-f0-9]{64}$", "maxLength": 64},
                             "waybill_no": _BILL}.get(field, _ID)
            conditions.append({"if": {"properties": {"kind": {"const": kind}}},
                               "then": {"required": [field], "properties": {"platform": {"enum": permitted}}}})
        yield _tool(CHECK, "按原编号只读核对单项进度。可直接传清单内的 recheck。orders 用 order_id，dispatch 用 "
                    "preview_id，service 和 pickups 用 ticket_ref，customer_print、driver_print、delivery 和 archive "
                    "用 waybill_no。入队不能证明出纸，查不到也禁止重发。",
                    {**_object(fields, "platform", "kind"), "maxProperties": 3, "allOf": conditions})
    quote = client.tools.get("request_route_quotes")
    if quote and quote.annotations and quote.annotations.readOnlyHint is True:
        item = {"order_id": _ID, "platform": _PLATFORM, "message": _TEXT}
        info = "整理带字段名的客户文字、两行收货与货物资料或 OCR 结果并查询三平台试算。每票须有独立 UUID v4，未选平台也可比价，定价和正式开单留给本人。"
        enabled = sorted(orders.form_platforms(client.tools)) if chrome else []
        schema = _object(item, "order_id", "message")
        if enabled:
            item["page_id"] = {"type": "integer", "minimum": 1, "maximum": 2147483647}
            schema.update({"if": {"required": ["page_id"]}, "then": {"required": ["platform"], "properties": {"platform": {"enum": enabled}}}})
            info += "明确指定平台和现有录入页 page_id 时才预填，不开新页。不同订单不能共用标签页。"
            yield _tool(FORM, "只读检查指定原站录入页。附上客户原文可重新核对资料与页面显示的价格。"
                        "不会填入、选择价格、正式开单或登记跟进。",
                        _object({"platform": {"type": "string", "enum": enabled}, "page_id": item["page_id"],
                                 "message": _TEXT}, "platform", "page_id"))
        else:
            info += "当前未接入浏览器或缺少开单后跟进权限，仅整理和试算。"
        yield _tool(PREPARE, info, _object({"orders": {
            "type": "array", "minItems": 1, "maxItems": 20, "items": schema}}, "orders"), write=bool(enabled))
    follow = platforms("follow_transport_order", write=True)
    if follow:
        fields = {"platform": {"type": "string", "enum": follow}, "order_id": _ID,
                  "checks": {"type": "integer", "minimum": 1, "maximum": 20, "default": 1},
                  "interval_seconds": {"type": "integer", "minimum": 15, "maximum": 300, "default": 30}}
        schema = _object(fields, "platform", "order_id")
        if client.supports("resume_order_print", "ronghui", write=True):
            fields["first_copy"] = {"type": "boolean"}
            schema.update({"if": {"required": ["first_copy"], "properties": {"first_copy": {"const": True}}},
                           "then": {"properties": {"platform": {"const": "ronghui"}}}})
        yield _tool(FOLLOW, "跟进开单前已登记的订单。默认只查一次。仅在确认仍未出单时按 interval_seconds"
                    " 间隔等待，累计最多检查 checks 次。first_copy 明确为 true 时允许符合条件的融辉客户联首打，"
                    "缺省不打印。查询失败或结果不明时停止。不会正式开单或重打。", schema, write=True)
    if platforms("verify_best_issued_order") == ["best"]:
        yield _tool(BEST, "根据客户原始资料和人工提供的正式百世主单号，独立核对七项原单资料。",
                    _object({"message": _TEXT, "waybill_no": _BILL}, "message", "waybill_no"))


def _scope(client):
    return tuple(sorted((name, json.dumps(spec.inputSchema, sort_keys=True),
                         getattr(spec.annotations, "readOnlyHint", None)) for name, spec in client.tools.items()))


def _reply(data, *, error=False):
    message = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return types.CallToolResult(content=[types.TextContent(type="text", text=message)],
                                structuredContent=data, isError=error)


def build_assistant(local_session, private, *, chrome=None):
    """The caller owns the initialized sessions. Use a fresh instance for each client."""
    server = Server("boyi-transport", version="1.0.0", instructions=(
        "只使用本人授权的运输工具。报价与正式开单由本人决定。不要推断缺失金额或业务结果，"
        "不得用另一客户端重试。先看 coverage，再查看 money、verification、其他待复核事项及 todo 待办。"))
    cache, guard = reports.Reports(), asyncio.Lock()

    async def available():
        client = Client(private)
        await client.load()
        return {t.name: t for t in _catalog(client, chrome is not None)}, client

    @server.list_tools()
    async def list_tools():
        try:
            catalog, _ = await available()
            return list(catalog.values())
        except Exception:
            return []

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        trace = uuid4().hex

        def error(status, message):
            return _reply({"status": status, "request_id": trace, "message": message, "retry_allowed": False}, error=True)

        if guard.locked():
            return error("busy", "本客户端仍在处理上一批业务，请先核对进度。")
        async with guard:
            try:
                tools, client = await available()
                scope = _scope(client)
                if name not in tools or not Draft202012Validator(tools[name].inputSchema).is_valid(arguments):
                    return error("denied", "此操作或参数不在当前授权内，未发起操作。")
            except Exception:
                return error("unavailable", "无法核实当前工具授权，未发起操作。")
            context = server.request_context
            token = getattr(context.meta, "progressToken", None)
            completed = 0

            async def update(item):
                nonlocal completed
                completed += 1
                if token is None:
                    return
                if item["kind"] == "waiting":
                    message = f"尚未查到人工开出的新单，{item['interval']} 秒后再查。"
                elif item["kind"] == "order_prepared":
                    message = "已核对一票客户资料。"
                else:
                    message = "已检查一项数据来源" if item["kind"] == "coverage" else "已记录一项业务结果"
                await context.session.send_progress_notification(
                    progress_token=token, progress=completed, total=item.get("total"), message=message)

            try:
                if name == REPORT:
                    result = cache.page(scope, **arguments)
                elif name == CHECK:
                    result = await outcomes.check(client, **arguments)
                elif name == page_checks.CONTACT:
                    result = await page_checks.contact(local_session, client, chrome, **arguments)
                elif name == page_checks.BEST:
                    result = await page_checks.best_delivery(local_session, client, chrome, **arguments)
                elif name == PREPARE:
                    items = await orders.prepare_orders(local_session, private, arguments["orders"], chrome=chrome,
                                                        progress=update)
                    result = {"items": items, "total": len(items), "price_accepted": False, "issued_by_agent": False}
                elif name == FORM:
                    result = await orders.review_form(local_session, chrome, **arguments)
                elif name == FOLLOW:
                    result = await orders.follow_order(private, **arguments, progress=update)
                elif name == BEST:
                    result = await orders.verify_best(local_session, private, **arguments)
                elif name in (REVIEW, PROCESS):
                    observed = await daily.run_day(private, **arguments, progress=update)
                    result = cache.add(observed, scope)
                else:
                    return error("denied", "未授权此操作。")
                return _reply({**result, "request_id": trace})
            except Exception:
                if name == REPORT:
                    return error("unavailable", "清单已过期、工具权限已变化或页码无效。")
                if tools[name].annotations.readOnlyHint:
                    return error("failed", "无法取得完整查询结果，请核对日期、范围和原记录。")
                return error("unknown", "无法核实全部结果，请查原执行记录，不要重复提交。")

    return server


@asynccontextmanager
async def assistant(private, *, chrome=None):
    """Keep order intake and form templates inside a private in-memory MCP connection."""
    server = build_server(local_tools=local.TOOLS, local_handler=local.execute)
    async with create_connected_server_and_client_session(server) as local_session:
        yield build_assistant(local_session, private, chrome=chrome)


async def serve(private, *, chrome=None):
    """Publish only the fixed workflows on stdio, never the underlying browser capability."""
    from mcp.server.stdio import stdio_server

    async with assistant(private, chrome=chrome) as server, stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())
