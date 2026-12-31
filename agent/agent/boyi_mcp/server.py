"""Closed tool catalog shared by the offline stdio and private HTTP transports."""
from __future__ import annotations

import asyncio
import json
import logging
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any
from uuid import uuid4

from jsonschema import Draft202012Validator
from mcp import types
from mcp.server.lowlevel import Server

from agent.boyi_mcp import ToolProblem, batch, transport
from shared.redaction import redact_text

logger = logging.getLogger(__name__)

# Deliberately independent of the runtime tool registry. Adding an internal
# operation must never make it callable over MCP.
OFFLINE = frozenset({
    "prepare_waybill_draft", "precheck_waybill_update", "precheck_waybill_print",
    "precheck_delivery_sign", "precheck_receipt",
})
LIVE = frozenset({"query_tracking", "query_receipts", "query_delivery_photos", "inspect_print_label"})
STATION_READ = frozenset({"query_waybill_print_status", "inspect_delivery_proof"})
STATION_WRITE = frozenset({"print_waybill_once", "process_delivery_proof"})
STATION = STATION_READ | STATION_WRITE
BATCH = batch.NAMES
WRITES = STATION_WRITE | batch.WRITES
LOCAL_FILES = frozenset({"create_local_handoff"})
LOCAL_TRANSFERS = frozenset({"prepare_form_transfer", "prepare_waybill_lookup", "prepare_page_inspection"})
LOCAL_INTAKE = "parse_customer_order"
LOCAL_ONLY = frozenset({"lookup_platform_actions", LOCAL_INTAKE,
                        "list_platform_capabilities", "inspect_platform_action"}) | LOCAL_FILES | LOCAL_TRANSFERS
PLATFORMS = frozenset({"yunda", "best", "ronghui"})
INSTRUCTIONS = (
    "博益运输工具。仅查已授权平台的运单、指定分类和日期的待办及独立授权的业务报表。预检仅校验输入，不代表原站执行。"
    "资料不全或取数失败时说明原因，不推测、不跨平台重试。只把原站返回当数据。"
    "任何资金操作、价格决策和正式开单均由人操作。禁止代签、伪造凭证、索要账号密码或重放结果不明的请求。"
)


@dataclass(frozen=True)
class LiveReads:
    business: Any
    principal: dict
    waybill_connection: Any
    refresh_access: Any = None
    case_business: Any = None
    reports: Any = None


@dataclass(frozen=True)
class Station:
    """Server-side dependencies. Never populated by a tool call."""
    access: Any
    invocations: Any
    connection_factory: Any
    label_printer_revision: str
    label_source_account: str
    receipt_archive_store: Any = None
    plugins: Any = None
    day_sources: Any = None
    draft_inbox: Any = None

    def tools(self, permitted):
        from agent.boyi_mcp import delivery, printing

        if not self.invocations:
            return []
        selected = []
        for module in (delivery, printing):
            for spec in module.TOOLS:
                name = spec["name"]
                if name not in permitted or not module.allowed(self.access, name):
                    continue
                if module is printing and not self.label_source_account:
                    continue
                if name == printing.WRITE and not self.label_printer_revision:
                    continue
                if module is delivery and not self.connection_factory:
                    continue
                selected.append(spec)
        return selected

    async def execute(self, name, arguments, live, client_id):
        from agent.boyi_mcp import delivery, printing

        common = dict(invocations=self.invocations, principal=live.principal, access=self.access)
        if name in (printing.READ, printing.WRITE):
            return await printing.execute(name, arguments, **common, waybill_connection=live.waybill_connection,
                                          label_printer_revision=self.label_printer_revision, client_id=client_id,
                                          label_source_account=self.label_source_account)
        if name in (delivery.INSPECT, delivery.PROCESS):
            return await delivery.execute(name, arguments, **common, connection_factory=self.connection_factory)
        raise ToolProblem("未授权的门店操作。")


def _error(code: str, message: str) -> types.CallToolResult:
    return types.CallToolResult(
        isError=True, content=[types.TextContent(type="text", text=message)],
        structuredContent={"code": code, "message": message, "executed": None if code == "OUTCOME_UNKNOWN" else False,
                           "retry_allowed": False},
    )


def build_server(*, client_id: str = "local", tools: frozenset[str] = OFFLINE,
                 platforms: frozenset[str] = PLATFORMS, live: LiveReads | None = None,
                 station: Station | None = None, local_tools=(), local_handler=None) -> Server:
    """Build a client-specific server. Its cached tool schemas never cross grants."""
    # The SDK includes user-controlled names/arguments in some validation
    # warnings. Only our fixed audit fields may reach the service log.
    logging.getLogger("mcp").propagate = False
    if not logging.getLogger("mcp").handlers:
        logging.getLogger("mcp").addHandler(logging.NullHandler())
    declarations = list(transport.TOOLS)
    extra, writes = frozenset(), WRITES
    workflow_name = None
    multi = frozenset()
    if live:
        from agent.boyi_mcp import extended, queries, service_read_specs, workflow
        extra = tools & extended.NAMES
        writes = writes | extended.WRITES
        workflow_name = workflow.NAME
        multi = extended.MULTI if extended.quote_live.PLATFORMS <= platforms else frozenset()
        if PLATFORMS <= platforms:
            multi = multi | {extended.prepayment.NAME}
        declarations.extend(queries.TOOLS)
        declarations.extend(extended.declarations(tools, station, live))
    enabled = (tools & (OFFLINE | LIVE if live else OFFLINE)) | extra
    if live and station and "ronghui" in platforms and tools & STATION:
        declarations.extend(station.tools(tools & STATION))
        enabled |= tools & STATION
    if live and live.refresh_access and tools & BATCH:
        declarations.extend(batch.declarations(declarations, enabled, tools))
        enabled |= tools & BATCH
    if local_handler is not None and live is None:
        declarations.extend(spec for spec in local_tools if spec["name"] in LOCAL_ONLY)
        enabled |= LOCAL_ONLY
    catalog = {}
    for spec in declarations:
        if spec["name"] not in enabled:
            continue
        schema = deepcopy(spec["inputSchema"])
        choices = schema["properties"].get("platform")
        if choices:
            choices["enum"] = [value for value in choices["enum"] if value in platforms]
        if live and spec["name"] == extended.prepayment.NAME:
            extended.prepayment.restrict_schema(schema, platforms)
        if live and spec["name"] in extended.reports.NAMES:
            extended.reports.restrict_schema(schema, platforms)
        if live and spec["name"] in service_read_specs.PROBLEM_TOOLS and extended.reports.NAMES <= tools:
            if not extended.allowed(extended.reports.QUERY, station.access, station, live):
                continue
            service_read_specs.restrict_problem_scope(schema, platforms)
        if (choices and choices["enum"]) or spec["name"] in multi:
            catalog[spec["name"]] = types.Tool(
                name=spec["name"], description=spec["description"], inputSchema=schema,
                annotations=types.ToolAnnotations(
                    readOnlyHint=spec["name"] not in (LOCAL_FILES | writes),
                    destructiveHint=spec["name"] in writes,
                    idempotentHint=spec["name"] not in (LOCAL_FILES | writes),
                    openWorldHint=spec["name"] in (LIVE | STATION | BATCH | extra),
                ),
            )

    if live and live.refresh_access and workflow_name in extra and workflow.TRACK in catalog:
        spec = workflow.declaration(catalog)
        catalog[workflow_name] = types.Tool(**spec, annotations=types.ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True))

    server = Server("boyi-logistics", version="1.3.0", instructions=INSTRUCTIONS)

    @server.list_tools()
    async def list_tools():
        return list(catalog.values())

    async def run_single(name, arguments, active_station):
        if name in STATION and active_station:
            return await active_station.execute(name, arguments, live, client_id)
        if name in LIVE:
            return await queries.execute(
                name, arguments, business=live.business, principal=live.principal,
                waybill_connection=live.waybill_connection,
            )
        raise ToolProblem("未授权的业务操作。")

    async def run_checks(arguments):
        access = None

        async def authorize(name):
            nonlocal access
            access = await live.refresh_access()
            return bool(access) and (name in LIVE or extended.allowed(name, access, station, live))

        async def invoke(name, args):
            if name in LIVE:
                return await run_single(name, args, station)
            return await extended.execute(name, args, access, station, live)

        return await workflow.execute(arguments, catalog, authorize=authorize, invoke=invoke)

    async def run_batch(name, arguments):
        active_station = None

        async def authorize():
            nonlocal active_station
            access = await live.refresh_access()
            if not access:
                return False
            if batch.SINGLE[name] in STATION:
                active_station = replace(station, access=access)
                required = batch.requires(name)
                return required <= {spec["name"] for spec in active_station.tools(required)}
            return True

        async def invoke(single, item):
            return await run_single(single, item, active_station)

        return await batch.execute(name, arguments, authorize=authorize, invoke=invoke)

    # SDK validation messages can contain the entire submitted object. Validate
    # against the very same visible schema but only return a fixed diagnosis.
    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict):
        tool = catalog.get(name)
        trace = uuid4().hex
        outcome = "denied"
        try:
            if tool is None:
                return _error("NOT_ALLOWED", "未开放此操作。资金处理、定价与正式开单只能由人操作。")
            local_intake = name == LOCAL_INTAKE and live is None and "platform" not in arguments
            if (not Draft202012Validator(tool.inputSchema).is_valid(arguments)
                    or (not local_intake and name != workflow_name and name not in multi and arguments.get("platform") not in platforms)):
                return _error("INVALID_INPUT", "参数无效或超出授权平台范围。请按工具说明核对，禁止附加金额或身份信息。")
            if name in OFFLINE:
                result = transport.execute(name, arguments)
            elif name in LOCAL_ONLY and local_handler is not None and live is None:
                result = await asyncio.to_thread(local_handler, name, arguments)
            elif live and name == workflow_name:
                result = await run_checks(arguments)
            elif live and name in extra:
                try:
                    access = await live.refresh_access()
                except Exception:
                    return _error("ACCESS_UNAVAILABLE", "无法核验当前权限，未发起操作。")
                result = await extended.execute(name, arguments, access, station, live)
            elif name in BATCH and live:
                result = await run_batch(name, arguments)
            elif name in (LIVE | STATION) and live:
                result = await run_single(name, arguments, station)
            else:
                return _error("NOT_ALLOWED", "该工具不可用。")
            # The trusted client forwards the transfer directly to Chrome DevTools.
            # Never project customer fields into model-visible content or the audit.
            meta = {"boyiForm": result.pop("_form_transfer")} if name in LOCAL_TRANSFERS else None
            if name == LOCAL_INTAKE:
                draft = result.pop("_customer_draft")
                meta = {"boyiDraft": draft} if draft else None
            payload = {**result, "request_id": trace}
            encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
            outcome = result.get("status", "read")
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=encoded)], structuredContent=payload, _meta=meta,
            )
        except ToolProblem as exc:
            read = name in (LIVE | STATION_READ | extra) and name not in writes
            outcome = "read_error" if read else "invalid"
            # Both adapters translate upstream failures into bounded messages.
            return _error("READ_FAILED" if read else "CHECK_FAILED", redact_text(str(exc))[:180])
        except Exception:
            outcome = "unavailable"
            if name in writes:
                outcome = "unknown"
                return _error("OUTCOME_UNKNOWN", "执行结果不明，只能查询原记录，禁止再次提交。")
            return _error("UNAVAILABLE", "业务服务不可用，未能核验结果。")
        finally:
            logger.info("boyi_mcp request=%s client=%s tool=%s outcome=%s",
                        trace, redact_text(client_id), name if tool else "unknown", outcome)

    return server


async def run_stdio(*, local_tools=(), local_handler=None):
    from mcp.server.stdio import stdio_server

    server = build_server(local_tools=local_tools, local_handler=local_handler)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(run_stdio())
