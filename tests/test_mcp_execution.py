"""MCP protocol invariants common to signed HTTP, local page and V2 tool calls."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from mcp import types

from shared.mcp_business import (
    business_request, business_response, parse_business_request, read_business_response,
)
from shared.mcp_execution import ToolRejected, ToolSet, active_tools, call_request


def test_catalog_is_projected_defensively_and_invocation_preserves_native_context():
    tools = ToolSet()
    schema = {"type": "object", "properties": {"code": {"type": "string"}},
              "required": ["code"], "additionalProperties": False}

    def check(context, arguments):
        assert active_tools() == ("sample.read",)
        assert arguments == {"code": "test"}
        return context

    tools.register("sample.read", check, description="read", schema=schema, read_only=True)
    tools.register("sample.write", check, description="write")
    allowed = tools.list_tools(lambda name: name == "sample.read")
    assert isinstance(allowed, types.ListToolsResult)
    assert [t.name for t in allowed.tools] == ["sample.read"] and allowed.tools[0].annotations.readOnlyHint
    allowed.tools[0].inputSchema.clear()
    good = call_request("sample.read", {"code": "test"})
    marker = object()
    assert tools.call(good, context=marker) is marker
    assert asyncio.run(tools.acall(good, context=marker)) is marker
    for request in (call_request("unknown", {}), call_request("sample.read", {"code": 1}),
                    call_request("sample.read", {"code": "test", "principal": "admin"})):
        with pytest.raises(ToolRejected):
            tools.call(request, context=marker)
    assert active_tools() == ()


def test_nested_and_concurrent_calls_do_not_leak_identity_or_tool_state():
    async def run():
        tools = ToolSet()

        async def execute(ctx, args):
            await asyncio.sleep(0)
            assert active_tools() == (ctx,)
            if ctx == "fail":
                raise RuntimeError("fixture")
            return ctx
        for name in ("read", "fail"):
            tools.register(name, execute, description=name)
        outputs = await asyncio.gather(
            *(tools.acall(call_request(n, {}), context=n) for n in ("read", "fail")),
            return_exceptions=True,
        )
        assert outputs[0] == "read" and isinstance(outputs[1], RuntimeError)
        assert active_tools() == ()
    asyncio.run(run())


def test_closed_request_binds_identity_operation_arguments_and_budget():
    rid = str(uuid4())
    request = business_request("tracking_query", {"code": "A"}, rid, 30)
    parsed, original, timeout = parse_business_request("tracking_query", request)
    assert original == rid and timeout == 30 and parsed.params.name == "business.tracking_query"
    for change in ({"id": True}, {"id": None}, {"id": "not-a-uuid"}, {"extra": {}}, {"jsonrpc": "1.0"},
                   {"method": "tools/list"}, {"params": []}):
        with pytest.raises(ValueError):
            parse_business_request("tracking_query", {**request, **change})
    for change in ({"arguments": None}, {"name": "business.receipts-audit"},
                   {"_meta": {"cn.boyi/timeoutSec": True}}, {"_meta": {"cn.boyi/timeoutSec": 601}},
                   {"_meta": {"principal": "admin"}}, {"role": "admin"}):
        with pytest.raises(ToolRejected):
            parse_business_request("tracking_query", {**request, "params": {**request["params"], **change}})


def test_partial_read_and_unknown_write_cannot_become_success():
    rid = str(uuid4())
    for data in ({"ok": False, "data": {"rows": [1], "complete": False}, "error": {"code": "PARTIAL"}},
                 {"ok": False, "data": None, "error": {"code": "WRITE_OUTCOME_UNKNOWN"}},
                 {"ok": True, "data": {"scanned_at": None}, "error": None}):
        wire = business_response(rid, data)
        assert read_business_response(rid, wire) == data
        with pytest.raises(ToolRejected):
            read_business_response(str(uuid4()), wire)
        for key, value in (("isError", data["ok"]), ("content", [{}]), ("structuredContent", {"ok": True})):
            other = deepcopy(wire)
            other["result"][key] = value
            with pytest.raises(ToolRejected):
                read_business_response(rid, other)


@pytest.mark.parametrize("payload", [None, 0, False, [], "pending"])
def test_invalid_success_payload_cannot_be_shown_as_a_valid_read_or_write(payload):
    rid = str(uuid4())
    wire = business_response(rid, {"ok": True, "data": payload, "error": None})
    with pytest.raises(ToolRejected, match="MCP_INVALID_RESPONSE"):
        read_business_response(rid, wire)


def test_read_only_subset_keeps_original_contract_and_excludes_every_other_binding():
    tools = ToolSet()
    tools.register("photos", lambda ctx, args: (ctx, active_tools()), read_only=True, description="read",
                   schema={"type": "object", "additionalProperties": False})
    tools.register("other", lambda *_: None, read_only=True, description="unrelated read")
    tools.register("audit", lambda *_: None, description="write")
    subset = tools.read_only_subset("photos")
    assert subset.call(call_request("photos", {}), context="task") == ("task", ("photos",))
    with pytest.raises(ToolRejected, match="MCP_ARGUMENTS_INVALID"):
        subset.call(call_request("photos", {"actor_id": "other"}), context="task")
    for name in ("audit", "absent"):
        with pytest.raises(ToolRejected, match="MCP_READ_TOOL_REQUIRED"):
            tools.read_only_subset("photos", name)
    with pytest.raises(ToolRejected, match="MCP_TOOL_UNAVAILABLE"):
        subset.call(call_request("other", {}), context="task")
    subset.register("private", lambda *_: None, description="local only", read_only=True)
    assert [t.name for t in tools.list_tools(lambda _: True).tools] == ["photos", "other", "audit"]
