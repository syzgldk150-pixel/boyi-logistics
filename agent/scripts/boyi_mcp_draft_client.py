"""Windows-to-ECS draft-only desktop connection. Never forward the live tool catalog."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from uuid import UUID

from jsonschema import Draft202012Validator
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from agent.boyi_mcp.draft_protocol import CREATE, NAMES, STATUS, TOOLS
from agent.waybill_order.labels import LABELS, REQUIRED
from scripts.boyi_mcp_workstation import private_session

HOST = "100.107.181.3:19443"
CERTIFICATE = "boyi.homes"
_SCHEMAS = {t["name"]: t["inputSchema"] for t in TOOLS}
_MISSING = tuple(LABELS[k] for k in REQUIRED if not k.startswith("receiver_"))
_REFUSALS = {
    "INVALID_INPUT": "请核对交接编号与一票客户原文。",
    "NOT_ALLOWED": "未获得本人草稿权限，请核对账号绑定。",
    "CHECK_FAILED": "请核对一票收件姓名、完整手机、地址、计量单位和原交接编号。费用及操作要求请另行处理。",
    "READ_FAILED": "暂时无法核对原交接结果，请保留原编号，不要重传。",
}


def _reply(data, error=False):
    return types.CallToolResult(isError=error, structuredContent=data, content=[
        types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False, allow_nan=False)),
    ])


def _verified(reply, name, transfer):
    data = reply.structuredContent or {}
    if reply.isError:
        # Never echo upstream diagnostics, including content that looks like a safe rejection.
        if data.get("code") in _REFUSALS:
            return _reply({"status": "blocked", "transfer_id": transfer, "retry_allowed": False,
                           "message": _REFUSALS[data["code"]]}, True)
        raise ValueError
    keys = ("retry_allowed", "issued_by_agent", "price_accepted", "submitted")
    if data.get("transfer_id") != transfer or any(data.get(k) is not False for k in keys):
        raise ValueError
    status = data.get("status")
    result = {"status": status, "transfer_id": transfer, **dict.fromkeys(keys, False)}
    if status == "no_data" and name == STATUS:
        return _reply({**result, "message": "未查到本次交接记录，请核对原编号，不要重传。"})
    if status not in {"draft_verified", "handed_over"}:
        raise ValueError
    key = data["order_id"]
    if str(UUID(key, version=5)) != key or data["review_path"] != "/ocr/boyi/frame#draft=" + key:
        raise ValueError
    result.update(order_id=key, review_url="https://" + CERTIFICATE + data["review_path"])
    if status == "draft_verified":
        missing = data["missing"]
        if not isinstance(missing, list) or missing != [label for label in _MISSING if label in missing]:
            raise ValueError
        result.update(missing=missing, message="本人草稿已回读。请打开手机后台或在飞书私聊发「开单记录」。未询价、未提交。")
    else:
        result.update(message="本人记录已更新，请打开原票核对。此次交接未覆盖原记录。")
    return _reply(result)


def build_client(connect):
    server = Server("boyi-order-draft")

    async def check(private):
        catalog = await asyncio.wait_for(private.list_tools(), 12)
        if (catalog.nextCursor or len(catalog.tools) != len(NAMES)
                or {t.name: t.inputSchema for t in catalog.tools} != _SCHEMAS
                or any(not t.annotations or t.annotations.readOnlyHint is not (t.name == STATUS) for t in catalog.tools)):
            raise PermissionError

    @server.list_tools()
    async def tools():
        try:
            async with connect() as private:
                await check(private)
        except Exception:
            return []
        return [types.Tool(**tool, annotations=types.ToolAnnotations(
            readOnlyHint=tool["name"] == STATUS, idempotentHint=tool["name"] == STATUS,
            destructiveHint=tool["name"] == CREATE, openWorldHint=True,
        )) for tool in TOOLS]

    @server.call_tool(validate_input=False)
    async def call(name, arguments):
        if name not in NAMES or not Draft202012Validator(_SCHEMAS[name]).is_valid(arguments):
            return _reply({"status": "blocked", "retry_allowed": False, "message": "请核对交接编号与一票客户原文。"}, True)
        transfer = arguments["transfer_id"]
        started = False
        try:
            async with connect() as private:
                await check(private)
                started = True
                reply = await asyncio.wait_for(private.call_tool(name, arguments), 35)
                return _verified(reply, name, transfer)
        except Exception:
            reason = "结果不明，请只用原编号核对，不要重传。" if started else "无法核实私网授权，未发送客户资料。"
            return _reply({"status": "unknown" if started else "unavailable", "transfer_id": transfer,
                           "retry_allowed": False, "message": reason}, True)

    return server


async def main():
    key = os.environ.pop("BOYI_MCP_WORKSTATION_KEY", "")
    if not key:
        raise PermissionError
    server = build_client(lambda: private_session(HOST, key, tls_name=CERTIFICATE))
    async with stdio_server() as streams:
        await server.run(*streams, server.create_initialization_options())


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception:
        sys.exit("草稿客户端未能启动，请检查本机授权和私网连接。")
