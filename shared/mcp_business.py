"""Signed internal MCP transport. The request target remains part of the permission check."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from mcp import types

from shared.mcp_execution import ToolRejected, call_request

BUSINESS_PREFIX = "/internal/v1/mcp/business/"
_TIMEOUT_KEY = "cn.boyi/timeoutSec"


def business_name(operation: str) -> str:
    return "business." + operation


def business_request(operation: str, params: dict, request_id: str, timeout_sec: int) -> dict:
    """Encode the canonical request before signing the exact HTTP path and bytes."""
    call = call_request(business_name(operation), params)
    message = call.model_dump(by_alias=True, exclude_none=True)
    message["params"]["_meta"] = {_TIMEOUT_KEY: timeout_sec}
    return {"jsonrpc": "2.0", "id": request_id, **message}


def parse_business_request(operation: str, body: Any) -> tuple[types.CallToolRequest, str, int]:
    """Reject batches, notifications, conflicting identities and route/tool mismatches."""
    if (not isinstance(body, dict) or set(body) != {"jsonrpc", "id", "method", "params"}
            or body["jsonrpc"] != "2.0" or body["method"] != "tools/call"):
        raise ToolRejected("MCP_INVALID_REQUEST")
    params, request_id = body["params"], body["id"]
    if (not isinstance(request_id, str) or str(UUID(request_id)) != request_id
            or not isinstance(params, dict) or set(params) != {"name", "arguments", "_meta"}
            or params["name"] != business_name(operation) or not isinstance(params["arguments"], dict)
            or not isinstance(params["_meta"], dict) or set(params["_meta"]) != {_TIMEOUT_KEY}):
        raise ToolRejected("MCP_INVALID_PARAMS")
    timeout_sec = params["_meta"][_TIMEOUT_KEY]
    if type(timeout_sec) is not int or not 1 <= timeout_sec <= 600:
        raise ToolRejected("MCP_INVALID_TIMEOUT")
    return call_request(params["name"], params["arguments"]), request_id, timeout_sec


def business_response(request_id: str, data: dict) -> dict:
    """Preserve partial reads and distinguish failed tool calls from transport errors."""
    result = types.CallToolResult(content=[], structuredContent=data, isError=data.get("ok") is not True)
    return {"jsonrpc": "2.0", "id": request_id, "result": result.model_dump(by_alias=True, exclude_none=True)}


def read_business_response(request_id: str, body: Any) -> dict:
    if (not isinstance(body, dict) or set(body) != {"jsonrpc", "id", "result"}
            or body["jsonrpc"] != "2.0" or body["id"] != request_id):
        raise ToolRejected("MCP_UNMATCHED_RESPONSE")
    result = body["result"]
    if not isinstance(result, dict) or set(result) != {"isError", "content", "structuredContent"}:
        raise ToolRejected("MCP_INVALID_RESPONSE")
    data = result["structuredContent"]
    if (result["content"] != [] or not isinstance(data, dict) or type(data.get("ok")) is not bool
            or result["isError"] is not (not data["ok"]) or not {"data", "error"} <= set(data)
            or (data["ok"] and (data["error"] is not None or not isinstance(data["data"], dict)))
            or (not data["ok"] and not isinstance(data["error"], dict))):
        raise ToolRejected("MCP_INVALID_RESPONSE")
    return data
