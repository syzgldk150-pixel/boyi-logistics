"""One workstation-only stdio connection for local tools and signed private business reads.

Start with the existing Windows credential loader. Only the predeclared server reads
can leave this process. Browser handoffs, customer drafts and credentials stay local.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from functools import partial
import json
import logging
import os
import re
import sys

from jsonschema import Draft202012Validator
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.memory import create_connected_server_and_client_session

from agent.boyi_mcp import batch, bill_reconciliation, prepayment, queries, reports, server, service_read_specs
from scripts import boyi_mcp_local as local
from scripts import boyi_bill_export as bills, boyi_problem_review, boyi_report_export as export
from shared import platform_reports, problem_registration as problem
from scripts.boyi_mcp_workstation import private_session

HOST = "100.107.181.3:19443"
TLS_NAME = "boyi.homes"
STATUS = "inspect_logistics_connection"
LEGACY_LOCAL = server.OFFLINE | server.LOCAL_ONLY
LOCAL = LEGACY_LOCAL | problem.NAMES
REMOTE = frozenset({
    "query_tracking", "batch_query_tracking", "query_receipts", "query_delivery_photos", "inspect_print_label",
    "query_carrier_sites", "query_service_problems", "inspect_service_problem", "query_service_cases",
    "query_service_work_orders", "query_service_exceptions", "query_prepayment_bills",
    "list_platform_reports", "query_platform_report",
})
_HINTS = types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
_HEALTH = types.Tool(name=STATUS, description="核验本机与博益私网 MCP 的连接和只读授权。区分本机模式和已接通，不查业务数据。",
                     annotations=_HINTS, inputSchema={"type": "object", "properties": {}, "additionalProperties": False})


def preview_tools():
    scopes = "、".join(item["label"] + "=" + item["account_id"] for item in problem.account_options())
    return {
        problem.PREPARE: types.Tool(
            name=problem.PREPARE,
            description="按用户指定的信息核对单票问题件草稿，列出缺项。仅本机校验，不上传、不查单、不发布。" + scopes,
            inputSchema=deepcopy(problem.SCHEMA),
            annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                                              idempotentHint=True, openWorldHint=False)),
        problem.REVIEW: types.Tool(
            name=problem.REVIEW,
            description="仅在本人明确要求打开核对窗口或给问题件附图时调用一次。在 Windows 本机浏览器显示原文，"
                        "由本人选图、拖入或粘贴，不接收文件路径或链接，不上传、不发布。" + scopes,
            inputSchema=deepcopy(problem.SCHEMA),
            annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                              idempotentHint=False, openWorldHint=False)),
    }


def read_catalog():
    """Use reviewed local descriptions and schemas. No tool, instruction or HTML from discovery is executed."""
    specs = [*queries.TOOLS, *service_read_specs.TOOLS, service_read_specs.SITE_TOOL, prepayment.TOOL,
             *reports.TOOLS, *batch.declarations(queries.TOOLS, REMOTE, REMOTE)]
    result = {}
    for spec in specs:
        name = spec["name"]
        schema = deepcopy(spec["inputSchema"])
        if name == prepayment.NAME:
            prepayment.restrict_schema(schema, server.PLATFORMS)
        if name in reports.NAMES:
            reports.restrict_schema(schema, server.PLATFORMS)
        if name in service_read_specs.PROBLEM_TOOLS:
            service_read_specs.restrict_problem_scope(schema, server.PLATFORMS)
        if name in result or schema.get("additionalProperties") is not False:
            raise ValueError("本机清单不完整。")
        result[name] = types.Tool(name=name, description=spec["description"], inputSchema=schema, annotations=_HINTS)
    if result.keys() != REMOTE or (REMOTE & (LOCAL | server.WRITES)):
        raise ValueError("私网只读清单与当前版本不一致。")
    return result


def _reply(data, *, failed=False):
    message = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return types.CallToolResult(content=[types.TextContent(type="text", text=message)],
                                structuredContent=data, isError=failed)


def _error(code, message):
    return _reply({"code": code, "message": message, "executed": False, "retry_allowed": False}, failed=True)


class _PrivateReadsNotConfigured(PermissionError):
    """No workstation binding was supplied to this process. No network check took place."""


def _offline(name, code, message, *, reason):
    if name != STATUS:
        return _error(code, message)
    return _reply({"status": "local_only", "code": code, "reason": reason, "message": message,
                   "local_tools": sorted(LOCAL), "remote_tools": [], "platforms": [],
                   "executed": False, "retry_allowed": False}, failed=True)


async def verified(remote, catalog):
    result = await asyncio.wait_for(remote.list_tools(), timeout=15)
    if (result.nextCursor or len(result.tools) != len(catalog)
            or {t.name: t.inputSchema for t in result.tools} != {n: t.inputSchema for n, t in catalog.items()}
            or any(not t.annotations or t.annotations.readOnlyHint is not True
                   or t.annotations.destructiveHint is not False or t.annotations.idempotentHint is not True
                   or t.annotations.openWorldHint is not True for t in result.tools)):
        raise PermissionError("只读授权清单或版本不符。")


def _remote_result(reply, name, args):
    data = reply.structuredContent
    if not isinstance(data, dict) or reply.meta:
        raise ValueError
    if reply.isError:
        if (set(data) != {"code", "message", "executed", "retry_allowed"} or data["executed"] is not False
                or data["retry_allowed"] is not False or not isinstance(data["message"], str)
                or len(data["message"]) > 240 or not re.fullmatch(r"[A-Z_]{1,48}", data["code"])):
            raise ValueError
        return _reply(data, failed=True)
    if (not re.fullmatch("[0-9a-f]{32}", data.get("request_id", ""))
            or data.get("executed", False) is not False
            or data.get("platform", args.get("platform")) != args.get("platform")):
        raise ValueError
    if name in service_read_specs.PROBLEM_TOOLS:
        service_read_specs.validate_problem_result(name, args, {k: v for k, v in data.items() if k != "request_id"})
    if name in reports.NAMES:
        scope = platform_reports.checked({**args, "action": "query" if name == reports.QUERY else "list"})
        platform_reports.validated_result(
            scope, {"ok": True, "data": {k: v for k, v in data.items() if k != "request_id"}}
        )
    if name == prepayment.NAME:
        prepayment.validate_result(args, {k: v for k, v in data.items() if k != "request_id"})
    return _reply(data)


def compose(local_session, local_catalog, connect):
    private = read_catalog()
    available = {t.name: t for t in local_catalog.tools}
    if local_catalog.nextCursor or len(local_catalog.tools) != len(LEGACY_LOCAL) or available.keys() != LEGACY_LOCAL:
        raise ValueError("本机物流工具与版本不一致。")
    available.update(preview_tools())
    available.update(private)
    available[export.NAME] = types.Tool(
        name=export.NAME, inputSchema=deepcopy(private[reports.QUERY].inputSchema),
        description=("仅在本人明确要求导出时，将已核对的原站报表保存为本机私有 CSV。"
                     "参数同 query_platform_report。省略 page 导出全部页，指定时只保存该页。"
                     "不接收文件路径，不发起平台导出任务，不发送给其他人。"),
        annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                          idempotentHint=False, openWorldHint=True))
    available[bills.VERIFY] = types.Tool(
        name=bills.VERIFY, inputSchema=bills.input_schema(private[prepayment.NAME].inputSchema),
        description=("仅在明确要求核对预付款账单时调用。按一个平台和一个账号，逐页核对流水和两次汇总。"
                     "日期成对填写，省略取北京今天。韵达不填分部只核对一级，指定分部只核对该分部。"
                     "不保存文件、不返回逐笔记录、不记账。"),
        annotations=_HINTS)
    available[bills.NAME] = types.Tool(
        name=bills.NAME, inputSchema=bills.input_schema(private[prepayment.NAME].inputSchema),
        description=("仅在本人明确要求导出预付款明细时，按指定平台和单一账单账号逐页核对后保存本机私有 CSV。"
                     "日期成对填写，省略取北京今天。韵达不填分部只取一级，指定分部只取该分部。"
                     "核对不全不生成文件。不接受路径，不发起原站任务，不记账。"),
        annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                          idempotentHint=False, openWorldHint=True))
    available[STATUS] = _HEALTH
    specs = {name: Draft202012Validator(t.inputSchema) for name, t in available.items()}
    app = Server("boyi-logistics", version="2.0.0", instructions=server.INSTRUCTIONS + (
        " 询问连接情况时使用 inspect_logistics_connection。状态为 local_only 时只能使用本机工具，不能查询实时业务。"
        " 已连接后查预付款账单用 query_prepayment_bills，指定账号逐笔核对用 reconcile_prepayment_bills。"
        "其他报表先用 list_platform_reports 核对具体账号的可查菜单。"
        " 按账号查已有记录用 query_platform_report。查融辉列出的图片数量或韵达回复数，先按同一账号和单号"
        "调用 query_service_problems，再用对应记录的引用调用 inspect_service_problem。不能把数量当作原图已核实。"
        " 单票问题件可用 prepare_problem_registration，需附图时由本人在 open_problem_review 窗口选图。"
        "不能将核对页当作已登记，也不能代替本人确认。"
        "本机清单仅供查找，连接中断或缺少授权时不要把历史记录当作查询结果。"))

    async def attempt(name, args):
        async with connect() as remote:
            await verified(remote, private)
            if name == STATUS:
                return _reply({"status": "connected", "read_only": True, "platforms": sorted(server.PLATFORMS),
                               "remote_tools": sorted(private), "local_tools": sorted(LOCAL)})
            reply = await asyncio.wait_for(remote.call_tool(name, args), timeout=230 if name == prepayment.NAME else 105)
            return _remote_result(reply, name, args)

    @app.list_tools()
    async def list_tools():
        visible = [available[name] for name in sorted(LOCAL | {STATUS})]
        try:
            await asyncio.wait_for(attempt(STATUS, {}), 15)
        except Exception:
            return visible
        return [*visible, *private.values(), available[export.NAME], available[bills.NAME], available[bills.VERIFY]]

    @app.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        if name not in specs or not isinstance(arguments, dict) or not specs[name].is_valid(arguments):
            return _error("INVALID_INPUT", "工具未授权或查询参数无效。")
        if name in problem.NAMES:
            try:
                preview = problem.summary(arguments)
            except ValueError as error:
                return _error("INVALID_INPUT", str(error))
            if name == problem.REVIEW:
                try:
                    await asyncio.to_thread(boyi_problem_review.open_window, arguments)
                except Exception:
                    return _error("LOCAL_UNAVAILABLE", "无法确认本机核对窗口已打开。请核对浏览器，未上传或登记。")
                preview["status"] = "review_page_delivered"
            return _reply(preview)
        if name in LEGACY_LOCAL:
            try:
                return await local_session.call_tool(name, arguments)
            except Exception:
                return _error("LOCAL_UNAVAILABLE", "本机操作未能核验，请检查本机环境。")
        try:
            if name == bills.VERIFY:
                try:
                    return _reply(await bills.verify(arguments, lambda query: attempt(prepayment.NAME, query)))
                except bill_reconciliation.BillCheckError as exc:
                    return _error("BILL_CHECK_INCOMPLETE", str(exc))
            if name in (export.NAME, bills.NAME):
                try:
                    if name == bills.NAME:
                        return _reply(await bills.export(arguments, lambda query: attempt(prepayment.NAME, query)))
                    return _reply(await export.export(arguments, lambda query: attempt(reports.QUERY, query)))
                except export.ExportError as exc:
                    return _error("EXPORT_INCOMPLETE", str(exc))
                except OSError:
                    return _error("EXPORT_UNAVAILABLE", "无法保存本机文件，请检查本机目录权限与存储空间。")
            return await attempt(name, arguments)
        except _PrivateReadsNotConfigured:
            return _offline(name, "ACCESS_DENIED", "当前客户端未配置私网只读授权，未发起连接。可查历史菜单、核对问题件草稿，"
                            "无法查询实时账单或登记问题件。", reason="PRIVATE_READS_NOT_CONFIGURED")
        except PermissionError:
            return _offline(name, "ACCESS_DENIED", "无法核验本机的博益私网授权，请检查人员、到期时间与只读清单。",
                            reason="AUTHORIZATION_UNVERIFIED")
        except (asyncio.TimeoutError, TimeoutError):
            return _offline(name, "TIMEOUT", "私网查询超时，未取得可核实的数据。", reason="TIMEOUT")
        except Exception:
            return _offline(name, "UNAVAILABLE", "私网连接或响应核验失败，请核对 Tailscale 和服务状态。",
                            reason="CONNECTION_UNVERIFIED")

    return app


@asynccontextmanager
async def unified(connect, *, installed_menu=False):
    handler = partial(local.execute, installed_menu=True) if installed_menu else local.execute
    local_app = server.build_server(local_tools=local.TOOLS, local_handler=handler)
    async with create_connected_server_and_client_session(local_app) as session:
        yield compose(session, await session.list_tools(), connect)


def connection_for(credential):
    def connect():
        if not credential:
            raise _PrivateReadsNotConfigured
        if not re.fullmatch(r"[A-Za-z0-9._~-]{43,256}", credential):
            raise PermissionError
        return private_session(HOST, credential, tls_name=TLS_NAME)
    return connect


async def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--installed-menu", action="store_true", help="固定使用本机安装的脱敏菜单快照")
    options = parser.parse_args()
    connect = connection_for(os.environ.pop("BOYI_MCP_WORKSTATION_KEY", ""))
    async with unified(connect, installed_menu=options.installed_menu) as app:
        async with stdio_server() as streams:
            await app.run(*streams, app.create_initialization_options())


if __name__ == "__main__":
    for logger in ("httpx", "httpcore", "mcp"):
        logging.getLogger(logger).addHandler(logging.NullHandler())
        logging.getLogger(logger).propagate = False
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception:
        sys.exit("无法启动博益物流客户端，请核对工作站授权和安装版本。")
