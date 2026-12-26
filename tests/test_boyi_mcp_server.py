"""Exercise both real MCP transports without an Agent process, network or database."""
import asyncio
import hashlib
import json
import os
import secrets
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from agent.boyi_mcp.http import PrivateMCP, ReadOnlyBusiness, configure, parse_grants
from agent.boyi_mcp.server import LIVE, LOCAL_FILES, LOCAL_ONLY, OFFLINE, STATION, STATION_READ, STATION_WRITE
from shared.identity_permissions import IdentityAccess

ROOT = Path(__file__).resolve().parents[1]
PEER = "100.100.0.12"
HOST = "mcp.example.invalid"
PERSON = "00000000-0000-4000-8000-000000000001"


def _grant(key):
    return dict(client_id="test", peer=PEER, account_id=7, person_id=PERSON,
                platforms=["best"], tools=["query_tracking", "prepare_waybill_draft"],
                sha256=hashlib.sha256(key.encode()).hexdigest(), expires="2099-01-01T00:00:00+08:00")


def _app(key, *, binding=None, enabled=True, **station):
    app = FastAPI()
    app.add_middleware(PrivateMCP)
    app.state.access = IdentityAccess(active=True, person_id=PERSON, agent={"business.query": "direct"})
    app.state.business = SimpleNamespace(invoke=AsyncMock(return_value={
        "ok": True, "data": {"type": "best", "found": True, "tracking_number": "8200000001",
                             "summary": {"route_count": 0}, "route_rows": [], "other": "不得回显"},
    }))
    if enabled:
        app.state.boyi_mcp = configure(
            host=HOST, clients=json.dumps([binding or _grant(key)]), business=app.state.business,
            identities=SimpleNamespace(account=lambda num: app.state.access if num == 7 else None),
            waybill_connection=None, **station,
        )

    @app.post("/internal/v1/business/public")
    async def internal():
        return {"still_internal": True}

    return app


def _client(app, key, peer=PEER):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(peer, 42)),
                             base_url=f"https://{HOST}", headers={"Authorization": f"Bearer {key}"})


@pytest.mark.parametrize("local", [True, False])
def test_stdio_real_sdk_local_only(local):
    async def run():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "scripts.boyi_mcp_local" if local else "agent.boyi_mcp.server"], cwd=str(ROOT),
            env={"PYTHONPATH": os.pathsep.join([str(ROOT / "agent"), str(ROOT), os.getenv("PYTHONPATH", "")])},
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            info = await session.initialize()
            assert info.serverInfo.name == "boyi-logistics"
            tools = (await session.list_tools()).tools
            assert {tool.name for tool in tools} == (OFFLINE | LOCAL_ONLY if local else OFFLINE)
            for tool in tools:
                assert tool.annotations.readOnlyHint == (tool.name not in LOCAL_FILES)
                assert tool.annotations.idempotentHint == (tool.name not in LOCAL_FILES)
                assert not tool.annotations.openWorldHint
            if local:
                attempt = await session.call_tool("create_local_handoff", {
                    "platform": "best", "waybill": {"price": "42"}, "path": "private.html"})
                assert attempt.isError
            result = await session.call_tool("prepare_waybill_draft", {"platform": "best", "waybill": {}})
            assert not result.isError and result.structuredContent["executed"] is False
            assert result.structuredContent["status"] == "blocked"
            assert (await session.call_tool("query_tracking", {})).isError

    asyncio.run(run())


def test_http_real_sdk_and_data_boundaries():
    async def run():
        key = secrets.token_urlsafe(32)
        app = _app(key)
        async with _client(app, key) as client:
            async with streamable_http_client(f"https://{HOST}/mcp", http_client=client) as (rx, tx, _):
                async with ClientSession(rx, tx) as session:
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    assert {t.name for t in tools} == set(_grant(key)["tools"])
                    assert all(t.inputSchema["properties"]["platform"]["enum"] == ["best"] for t in tools)
                    for name in ("pay", "save_waybill", "create_waybill", "sign", "run_tool", "http.request",
                                 "platform-waybill-print-log", "query_receipts", *LOCAL_ONLY, *STATION):
                        assert (await session.call_tool(name, {})).isError
                    args = {"platform": "best", "waybill_no": "8200000001"}
                    for params in ({"platform": "ronghui"}, {"actor_id": "42"}, {"account_id": "default"},
                                   {"roles": ["super_admin"]}, {"confirm": True}, {"price": "不得回显"}):
                        result = await session.call_tool("query_tracking", {**args, **params})
                        assert result.isError and "不得回显" not in result.content[0].text
                    assert app.state.business.invoke.await_count == 0
                    result = await session.call_tool("query_tracking", args)
                    assert not result.isError and result.structuredContent["data_status"] == "no_scans"
                    assert "不得回显" not in result.content[0].text
                    assert app.state.business.invoke.await_args.kwargs["principal"] == {
                        "actor_id": "7", "authenticated_by": "mcp_client", "roles": ["admin"], "actor_type": "mcp"}
                    app.state.business.invoke.side_effect = ValueError("不得回显")
                    failed = await session.call_tool("query_tracking", args)
                    assert failed.isError and "不得回显" not in failed.content[0].text
            for access in (IdentityAccess(), IdentityAccess(active=True, person_id=PERSON),
                           IdentityAccess(active=True, person_id="other", super_admin=True)):
                app.state.access = access
                assert (await client.post("/mcp", json={})).status_code == 403
            assert app.state.business.invoke.await_count == 2
    asyncio.run(run())


_STATION_BILL = {"platform": "ronghui", "waybill_no": "R90000000001"}
_STATION_CASES = [
    ("printing", "waybill.write", "query_waybill_print_status", "print_waybill_once", {}),
    ("delivery", "driver.delivery", "inspect_delivery_proof", "process_delivery_proof", {"proof_ref": "a" * 64}),
]


def _station_app(key, *, tools=STATION, **dependencies):
    binding = {**_grant(key), "platforms": ["ronghui", "best", "yunda"], "tools": sorted(tools)}
    services = {"invocations": object(), "connection_factory": object(), "label_printer_revision": "a" * 32,
                "label_source_account": "test-site"}
    app = _app(key, binding=binding, **{**services, **dependencies})
    app.state.access = IdentityAccess(active=True, person_id=PERSON, agent={"business.query": "direct"},
                                      console={"waybill.write": "operate", "driver.delivery": "operate"})
    return app


@pytest.mark.parametrize("module,permission,read,write,extra", _STATION_CASES)
def test_station_protocol_authorization_and_unknown_write(monkeypatch, module, permission, read, write, extra):
    from agent.boyi_mcp import delivery, printing

    adapter = AsyncMock(return_value={"status": "ready"})
    other = AsyncMock()
    monkeypatch.setattr(printing if module == "printing" else delivery, "execute", adapter)
    monkeypatch.setattr(delivery if module == "printing" else printing, "execute", other)
    key = secrets.token_urlsafe(32)
    app = _station_app(key)
    access = app.state.access
    args = {**_STATION_BILL, **extra}

    async def run():
        async with _client(app, key) as client:
            async with streamable_http_client(f"https://{HOST}/mcp", http_client=client) as (rx, tx, _):
                async with ClientSession(rx, tx) as session:
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    assert {tool.name for tool in tools} == STATION
                    for tool in tools:
                        assert tool.inputSchema["properties"]["platform"]["enum"] == ["ronghui"]
                        assert tool.annotations.openWorldHint is True
                        assert tool.annotations.readOnlyHint == (tool.name in STATION_READ)
                        assert tool.annotations.idempotentHint == (tool.name in STATION_READ)
                        assert tool.annotations.destructiveHint == (tool.name in STATION_WRITE)

                    invalid = [{"platform": "best"}, {"platform": "yunda"}, {"actor_id": "7"}, {"confirm": True},
                               {"pay": 0}, {"price": "不得回显"}, {"printer": "other"}, {"receipt_image": "raw"},
                               {"roles": ["super_admin"]}, {"client_id": "different"}, {"account_id": "other"}]
                    bad_inputs = [{**args, **diff} for diff in invalid]
                    bad_inputs.append(_STATION_BILL if extra else {**args, "proof_ref": "a" * 64})
                    for bad in bad_inputs:
                        denied = await session.call_tool(write, bad)
                        assert denied.isError and denied.structuredContent["code"] == "INVALID_INPUT"
                        assert denied.structuredContent["executed"] is False
                        assert "不得回显" not in denied.content[0].text
                    adapter.assert_not_awaited()
                    assert not (await session.call_tool(read, _STATION_BILL)).isError
                    adapter.assert_awaited_once()
                    assert adapter.await_args.args == (read, _STATION_BILL)
                    adapter.reset_mock()

                    # An adapter can detect an unknown outcome itself, or the
                    # transport may lose an acknowledgement for a different bill.
                    adapter.return_value = (printing._uncertain(True) if module == "printing" else
                                            {"status": "unknown", "executed": None, "retry_allowed": False})
                    uncertain = await session.call_tool(write, {**args, "waybill_no": "R90000000002"})
                    assert not uncertain.isError and uncertain.structuredContent["status"] == "unknown"
                    assert uncertain.structuredContent["executed"] is None
                    assert uncertain.structuredContent["retry_allowed"] is False
                    adapter.assert_awaited_once()
                    adapter.reset_mock()
                    adapter.side_effect = TimeoutError("不得回显")
                    unknown = await session.call_tool(write, args)
                    assert unknown.isError and unknown.structuredContent["code"] == "OUTCOME_UNKNOWN"
                    assert unknown.structuredContent["executed"] is None
                    assert unknown.structuredContent["retry_allowed"] is False
                    assert "不得回显" not in unknown.content[0].text
                    adapter.assert_awaited_once()
                    assert adapter.await_args.args == (write, args)
                    injected = adapter.await_args.kwargs
                    assert injected["principal"] == {"actor_id": "7", "roles": ["admin"],
                                                     "authenticated_by": "mcp_client", "actor_type": "mcp"}
                    assert injected["access"] is access
                    assert injected["invocations"] is app.state.boyi_mcp.invocations
                    if module == "printing":
                        assert injected["label_source_account"] == "test-site"
                        assert injected["client_id"] == "test" and injected["label_printer_revision"] == "a" * 32
                    else:
                        assert injected["connection_factory"] is app.state.boyi_mcp.connection_factory

                    # The same connected SDK client loses access on the next request.
                    app.state.access = replace(access, console={permission: "view"})
                    assert {t.name for t in (await session.list_tools()).tools} == {read}
                    denied = await session.call_tool(write, args)
                    assert denied.isError and denied.structuredContent["code"] == "NOT_ALLOWED"
                    app.state.access = replace(access, console={})
                    assert not (await session.list_tools()).tools
                    assert (await session.call_tool(read, _STATION_BILL)).isError
                    adapter.assert_awaited_once()
                    other.assert_not_awaited()
                    app.state.business.invoke.assert_not_awaited()
            app.state.access = replace(access, agent={})
            assert (await client.post("/mcp", json={})).status_code == 403
    asyncio.run(run())


@pytest.mark.parametrize("tools,deps,expected", [
    (STATION_READ, {}, STATION_READ),
    (STATION, {"invocations": None}, set()),
    (STATION, {"connection_factory": None}, {"query_waybill_print_status", "print_waybill_once"}),
    (STATION, {"label_source_account": ""}, STATION - {"print_waybill_once", "query_waybill_print_status"}),
    (STATION, {"label_printer_revision": ""}, STATION - {"print_waybill_once"}),
])
def test_station_tool_grants_and_required_services(tools, deps, expected):
    async def run():
        key = secrets.token_urlsafe(32)
        app = _station_app(key, tools=tools, **deps)
        async with _client(app, key) as client:
            async with streamable_http_client(f"https://{HOST}/mcp", http_client=client) as (rx, tx, _):
                async with ClientSession(rx, tx) as session:
                    await session.initialize()
                    assert {t.name for t in (await session.list_tools()).tools} == expected
                    for _, _, _, write, extra in _STATION_CASES:
                        if write not in expected:
                            result = await session.call_tool(write, {**_STATION_BILL, **extra})
                            assert result.isError and result.structuredContent["code"] == "NOT_ALLOWED"
    asyncio.run(run())


def test_station_grants_require_ronghui_and_matching_read():
    binding = _grant(secrets.token_urlsafe(32))
    for _, _, _, write, _ in _STATION_CASES:
        for platforms, tools in [(["best", "yunda"], STATION), (["ronghui"], {write}),
                                 (["ronghui"], {write, "query_tracking"})]:
            with pytest.raises(ValueError, match="授权配置无效"):
                parse_grants(json.dumps([{**binding, "platforms": platforms, "tools": sorted(tools)}]))


def test_deny_wrong_peer_credential_origin_path_method_revoked_or_expired():
    async def run():
        key = secrets.token_urlsafe(32)
        app = _app(key)
        expired = {**_grant(key), "expires": "2000-01-01T00:00:00Z"}
        for target, bearer, peer, code in (
            (_app(key, enabled=False), key, PEER, 404), (app, "bad", PEER, 401),
            (app, key, "192.0.2.3", 401), (_app(key, binding=expired), key, PEER, 401),
        ):
            async with _client(target, bearer, peer) as client:
                assert (await client.post("/mcp", json={})).status_code == code
        async with _client(app, key) as client:
            for headers in [{"Origin": "https://example.invalid"}, {"Host": "other.example.invalid"}]:
                assert (await client.post("/mcp", json={}, headers=headers)).status_code == 403
            assert (await client.get("/mcp")).status_code == 405
            assert (await client.post("/mcp?client=test")).status_code == 403
            assert (await client.post(f"http://{HOST}/mcp")).status_code == 403
            assert (await client.post("/internal/v1/business/public")).json() == {"still_internal": True}
            assert (await client.post("/mcp", content=b"x" * 140000)).status_code == 413
    asyncio.run(run())


def test_no_overbroad_grants_or_business_escape():
    key = secrets.token_urlsafe(32)
    valid = _grant(key)
    for diff in ({"sha256": key}, {"account_id": True}, {"peer": "127.0.0.1"}, {"platforms": []},
                 {"tools": ["create_waybill"]}, {"expires": "2099-01-01"}, {"extra": True},
                 *({"tools": [name]} for name in LOCAL_ONLY)):
        with pytest.raises(ValueError, match="授权配置无效") as result:
            parse_grants(json.dumps([{**valid, **diff}]))
        assert key not in str(result.value)
    with pytest.raises(ValueError):
        parse_grants(json.dumps([valid, valid]))
    assert configure(host="", clients="", identities=None, business=None, waybill_connection=None) is None
    assert configure(host=HOST, clients="invalid", identities=None, business=None, waybill_connection=None) is None
    assert len(LIVE) == 4 and not LIVE & OFFLINE
    for operation in ("platform-waybill-print-log", "customer-service-reply", "send-waybills-query", "receipts-audit"):
        with pytest.raises(PermissionError):
            asyncio.run(ReadOnlyBusiness(None).invoke(operation, {}))


def test_menu_search_is_scoped_paginated_and_uses_only_fixed_file(monkeypatch, tmp_path):
    from scripts import boyi_mcp_local as local
    path = tmp_path / "pages.json"
    monkeypatch.setattr(local, "_MENU", path)
    args = {"platform": "best", "keyword": "签收"}
    with pytest.raises(ValueError, match="清单"):
        local.execute("lookup_platform_actions", args)
    pages = [{"scope": "scope1", "platform": "best", "path": ["业务管理", f"示例入口{i}"],
              "actions": ["查看签收图", "查看签收图"]} for i in range(12)]
    pages.append({"scope": "scope2", "platform": "ronghui", "path": ["签收管理"], "actions": []})
    path.write_text(json.dumps({"captured_at": "2026-12-24T01:00:00Z", "pages": pages}), encoding="utf-8")
    result = local.execute("lookup_platform_actions", {**args, "page": 2})
    assert result["total"] == 12 and len(result["rows"]) == 2
    assert local.execute("lookup_platform_actions", {**args, "scope": "scope2"})["total"] == 0
    assert local.execute("lookup_platform_actions", {**args, "platform": "ronghui", "scope": "scope2"})["total"] == 1
    assert result["rows"][0]["observed_controls"] == ["查看签收图"]
    assert not result["rows"][0]["complete"] and not result["executed"]
    with pytest.raises(ValueError, match="名称"):
        local.execute("lookup_platform_actions", {"platform": "best", "keyword": " "})
    link = tmp_path / "link.json"
    link.symlink_to(path)
    monkeypatch.setattr(local, "_MENU", link)
    with pytest.raises(ValueError, match="清单"):
        local.execute("lookup_platform_actions", args)


def test_private_mcp_disabled_and_main_middleware_composition():
    import main
    installed = [m.cls.__name__ for m in main.app.user_middleware]
    assert installed.index("SlotAdmission") < installed.index("PrivateMCP") < installed.index("BaseHTTPMiddleware")

    async def run():
        async with _client(main.app, secrets.token_urlsafe(32)) as client:
            assert (await client.post("/mcp")).status_code == 404
            for path in ("/mcp/", "/internal/v1/health", "/internal/v1/business/tracking_query"):
                assert (await client.post(path, json={})).status_code in (401, 503)
    asyncio.run(run())
