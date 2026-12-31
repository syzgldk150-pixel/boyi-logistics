"""One real SDK session for local + protected HTTP tools; synthetic logistics sources."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from pathlib import Path
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.memory import create_connected_server_and_client_session as connected

from agent.boyi_mcp import extended, prepayment, reports, server
from scripts import boyi_mcp_unified as client
from tests.test_boyi_mcp_prepayment import fixture
from tests.test_boyi_mcp_server import HOST, _app, _client, _grant


def test_desktop_launcher_keeps_credentials_out_of_the_command_and_offline_session():
    script = Path(client.__file__).with_name("start_boyi_logistics.ps1").read_text(encoding="ascii")
    args, = (line for line in script.splitlines() if "$start.Arguments =" in line)
    assert "-m scripts.boyi_mcp_unified" in args and "PYTHON_DOTENV_DISABLED=1" in args
    assert ".Password" not in args and "WSLENV" not in args and "BOYI_MCP_WORKSTATION_KEY" not in args
    assert "else { '-u BOYI_MCP_WORKSTATION_KEY ' }" in script
    assert script.index("if ($EnablePrivateReads) {\n") < script.index("$vault.Retrieve(")
    assert script.count("Remove('BOYI_MCP_WORKSTATION_KEY')") >= 2
    assert "Start-Process" not in script and "Invoke-Expression" not in script
    assert "$start.UseShellExecute = $false" in script and "$start.CreateNoWindow = $true" in script
    assert "StandardInput.BaseStream.Flush()" in script and "StandardOutput.BaseStream.CopyToAsync" in script


def test_installed_menu_remains_separate_and_fails_closed(monkeypatch, tmp_path):
    from tests.test_boyi_mcp_catalog import RH, row, write

    menu = tmp_path / "desktop" / "pages.json"
    menu.parent.mkdir()
    monkeypatch.setattr(client.local, "_DIRECTORY", tmp_path)
    monkeypatch.setattr(client.local, "_MENU", write(tmp_path / "pages.json", [row("业务/另一快照", "查询")]))
    write(menu, [row("业务/历史页面", "查询")])

    async def run():
        async with client.unified(client.connection_for(""), installed_menu=True) as app, connected(app) as s:
            args = {**RH, "keyword": "业务"}
            lookup = await s.call_tool("lookup_platform_actions", args)
            assert lookup.structuredContent["rows"][0]["path"] == ["业务", "历史页面"]
            result = await s.call_tool(client.local.boyi_mcp_catalog.LIST, RH)
            assert "历史页面" in str(result.structuredContent) and "另一快照" not in str(result.structuredContent)
            assert (await s.call_tool("lookup_platform_actions", {**args, "menu": str(menu)})).isError
            menu.unlink()
            assert (await s.call_tool("lookup_platform_actions", args)).isError
            assert (await s.call_tool(client.local.boyi_mcp_catalog.LIST, RH)).isError
            assert client.local.execute("lookup_platform_actions", args)["rows"][0]["path"] == ["业务", "另一快照"]

    asyncio.run(run())


async def _check_question_round_trip(app, session):
    """Exercise Console wording through the actual desktop and HTTP SDKs with synthetic source rows."""
    from datetime import date

    from agent.boyi_mcp.page_chat import page_args, report_text
    from agent.tms_runtime.platform_reports import _adapter
    from shared.platform_reports import ACCOUNTS, PROBLEM_REPORTS
    from shared.problem_registration import account_options

    a_different_ticket = False

    async def read(operation, params, **kw):
        assert operation == reports.OPERATION
        platform, number = params["platform"], params["waybill_no"]
        spec, = (s for s in _adapter(platform).REPORTS if s.name == params["report"])
        field, stamp = {"ronghui": ("BILL_CODE", "REGISTER_DATE"), "best": ("code", "registerTime"),
                        "yunda": ("ship_no", "created_time")}[platform]
        data = {**params, **spec.describe(), "account": dict(ACCOUNTS[platform])[params["account_id"]],
                "status": "read", "total": 1, "page_size": 20, "has_more": False, "fetched_at": "2026-12-30 10:30:00",
                "columns": [{"field": field, "title": "运单号"}, {"field": stamp, "title": "时间"}],
                "rows": [{field: number[:-1] + "8" if a_different_ticket else number, stamp: "2026-12-27 12:20:30"}]}
        return {"ok": True, "data": data}

    app.state.business.invoke = AsyncMock(side_effect=read)
    for account in account_options():
        p = account["platform"]
        label = account["label"].replace(" · ", "")
        number = {"ronghui": "R12345678901", "yunda": "123456789", "best": "82000000001"}[p]
        for direction, verb in enumerate(("收到", "登记")):
            asked = page_args(f"查近7天{label}单号{number}有没有{verb}过问题件", date(2026, 12, 30))
            arguments = {k: v for k, v in asked.items() if k != "action"}
            reply = await session.call_tool(reports.QUERY, arguments)
            assert not reply.isError and reply.structuredContent["report"] == PROBLEM_REPORTS[p][direction]
            assert app.state.business.invoke.await_args.args == (reports.OPERATION, asked)
            assert ("收件记录", "登记记录")[direction] in report_text(reply.structuredContent)
    assert app.state.business.invoke.await_count == 12
    for extra in ({"content": "不得发送"}, {"image": "不得发送"}, {"confirm": True}, {"action": "save"}):
        assert (await session.call_tool(reports.QUERY, {**arguments, **extra})).isError
    assert app.state.business.invoke.await_count == 12
    a_different_ticket = True
    rejected = await session.call_tool(reports.QUERY, arguments)
    assert rejected.isError and "rows" not in (rejected.structuredContent or {})
    assert app.state.business.invoke.await_count == 13


def test_real_private_scope_desktop_specs_and_revocation(monkeypatch, tmp_path):
    from tests.test_boyi_mcp_bill_export import ARGS, ronghui

    monkeypatch.setattr(client.export, "ROOT", tmp_path / "exports")
    assert not (client.REMOTE & (server.WRITES | extended.WRITES))

    async def run():
        key = secrets.token_urlsafe(32)
        app = _app(key, binding={**_grant(key), "tools": sorted(client.REMOTE), "platforms": sorted(server.PLATFORMS)},
                   connection_factory=lambda: None)
        app.state.access = replace(app.state.access, super_admin=True)

        @asynccontextmanager
        async def connect():
            async with _client(app, key) as http:
                async with streamable_http_client(f"https://{HOST}/mcp", http_client=http) as (rx, tx, _):
                    async with ClientSession(rx, tx) as session:
                        await session.initialize()
                        yield session

        async with client.unified(connect) as desktop, connected(desktop) as session:
            result = await session.list_tools()
            exposed = client.LOCAL | client.REMOTE | {client.STATUS, client.export.NAME, client.bills.NAME, client.bills.VERIFY}
            assert {t.name for t in result.tools} == exposed
            bill_tool, = (t for t in result.tools if t.name == client.bills.NAME)
            assert not bill_tool.annotations.readOnlyHint and not bill_tool.annotations.destructiveHint
            assert bill_tool.inputSchema["required"] == ["platform", "account_id"]
            check, = (t for t in result.tools if t.name == client.bills.VERIFY)
            assert check.annotations.readOnlyHint and check.inputSchema == bill_tool.inputSchema
            assert not {"page", "head_only", "action", "path"} & check.inputSchema["properties"].keys()
            assert client.bills.VERIFY not in client.REMOTE
            for t in result.tools:
                if t.name in client.REMOTE:
                    assert t.annotations.readOnlyHint and not t.annotations.destructiveHint
            status = await session.call_tool(client.STATUS, {})
            assert not status.isError and status.structuredContent["read_only"] is True
            args = {"platform": "best", "waybill_no": "8200000001"}
            result = await session.call_tool("query_tracking", args)
            assert not result.isError
            assert "不得回显" not in json.dumps(result.structuredContent, ensure_ascii=False)
            for name, params in [("query_tracking", {**args, "customer_address": "hidden"}),
                                 ("process_delivery_proof", args), ("publish_problem", {})]:
                assert (await session.call_tool(name, params)).isError
            assert app.state.business.invoke.await_count == 1
            await _check_question_round_trip(app, session)

            async def read(op, params, **kw):
                assert op == prepayment.OPERATION
                return fixture(params)
            app.state.business.invoke = AsyncMock(side_effect=read)
            result = await session.call_tool(prepayment.NAME, {})
            assert not result.isError and len(result.structuredContent["accounts"]) == 6
            async def load_detail(op, params, **kw):
                assert op == prepayment.OPERATION
                return ronghui(params)

            app.state.business.invoke = AsyncMock(side_effect=load_detail)
            for bad in ({"platform": "ronghui"}, {**ARGS, "page": 1}, {**ARGS, "path": "local"}):
                assert (await session.call_tool(client.bills.VERIFY, bad)).isError
            assert app.state.business.invoke.await_count == 0
            verified = await session.call_tool(client.bills.VERIFY, ARGS)
            result = verified.structuredContent
            assert not verified.isError and result["verified_rows"] == 21 and result["status"] == "verified"
            assert result["file_created"] is False and not {"rows", "path", "exported"} & result.keys()
            assert result["summary_totals"]["net"] == result["detail_totals"]["net"] == "-2.10"
            assert app.state.business.invoke.await_count == 5 and not client.export.ROOT.exists()
            app.state.business.invoke.reset_mock()
            reply = await session.call_tool(client.bills.NAME, ARGS)
            assert not reply.isError and reply.structuredContent["exported"] == 21
            assert Path(reply.structuredContent["path"]).is_file()
            assert app.state.business.invoke.await_count == 5
            app.state.access = replace(app.state.access, super_admin=False)
            assert (await session.call_tool(client.bills.NAME, ARGS)).isError
            assert (await session.call_tool(client.bills.VERIFY, ARGS)).isError
            assert len(list(client.export.ROOT.iterdir())) == 1
            assert (await session.call_tool(prepayment.NAME, {})).isError
            assert {t.name for t in (await session.list_tools()).tools} == client.LOCAL | {client.STATUS}
    asyncio.run(run())


def test_no_network_for_local_tools_and_no_silent_online_fallback(monkeypatch):
    monkeypatch.setattr(client.local, "execute", lambda name, args: {"status": "offline", "tools": []})
    hits = []

    @asynccontextmanager
    async def offline():
        hits.append(True)
        raise ConnectionError("must stay private")
        yield

    async def run():
        async with client.unified(offline) as app, connected(app) as session:
            assert {t.name for t in (await session.list_tools()).tools} == client.LOCAL | {client.STATUS}
            count = len(hits)
            tools = await session.call_tool("list_platform_capabilities", {"platform": "best", "scope": "scope1"})
            assert not tools.isError and tools.structuredContent["status"] == "offline"
            assert len(hits) == count
            for name, params in [(client.STATUS, {}), (prepayment.NAME, {})]:
                reply = await session.call_tool(name, params)
                assert reply.isError and reply.structuredContent["retry_allowed"] is False
                assert "must stay private" not in str(reply)
                if name == client.STATUS:
                    assert reply.structuredContent["status"] == "local_only"
                    assert reply.structuredContent["reason"] == "CONNECTION_UNVERIFIED"
                    assert not reply.structuredContent["remote_tools"]
                else:
                    assert "local_tools" not in reply.structuredContent
    asyncio.run(run())


@pytest.mark.parametrize("mutation", ["extra", "write", "omitted", "schema", "cursor"])
def test_discovery_cannot_add_or_widen_tools(mutation):
    catalog = client.read_catalog()
    tools = [t.model_copy(deep=True) for t in catalog.values()]
    cursor = None
    if mutation == "extra":
        tools.append(tools[0])
    elif mutation == "write":
        tools[0].annotations.destructiveHint = True
    elif mutation == "omitted":
        tools.pop()
    elif mutation == "schema":
        tools[0].inputSchema["additionalProperties"] = True
    else:
        cursor = "more"
    remote = SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=tools, nextCursor=cursor)))
    with pytest.raises(PermissionError):
        asyncio.run(client.verified(remote, catalog))


def test_reply_scope_and_hidden_metadata_rejected():
    args = {"platform": "best", "account_id": "best_default"}
    good = {**args, "request_id": "0" * 32, "report": "签收查询"}
    for change in ({"platform": "yunda"}, {"account_id": "other"}, {"report": "other"}, {"executed": True}):
        with pytest.raises(ValueError):
            client._remote_result(types.CallToolResult(content=[], structuredContent={**good, **change}),
                                  reports.QUERY, {**args, "report": "签收查询"})
    with pytest.raises(ValueError):
        client._remote_result(types.CallToolResult(content=[], structuredContent=good, _meta={"hidden": "never"}),
                              reports.QUERY, {**args, "report": "签收查询"})


def test_missing_local_credential_stays_offline(monkeypatch):
    monkeypatch.setattr(client, "private_session", lambda *_a, **_kw: pytest.fail("no network without binding"))

    async def run():
        async with client.unified(client.connection_for("")) as app, connected(app) as session:
            assert {t.name for t in (await session.list_tools()).tools} == client.LOCAL | {client.STATUS}
            status = await session.call_tool(client.STATUS, {})
            info = status.structuredContent
            assert status.isError and info["code"] == "ACCESS_DENIED" and info["status"] == "local_only"
            assert info["reason"] == "PRIVATE_READS_NOT_CONFIGURED" and "未发起连接" in info["message"]
            assert set(info["local_tools"]) == client.LOCAL and info["remote_tools"] == info["platforms"] == []
            assert info["executed"] is False and info["retry_allowed"] is False
            blocked = await session.call_tool(prepayment.NAME, {})
            assert blocked.isError and "local_tools" not in blocked.structuredContent
        async with client.unified(client.connection_for("invalid")) as app, connected(app) as session:
            status = await session.call_tool(client.STATUS, {})
            assert status.isError and status.structuredContent["reason"] == "AUTHORIZATION_UNVERIFIED"
            assert "invalid" not in str(status.structuredContent)
    asyncio.run(run())


def test_workstation_checks_the_whole_report_before_display(monkeypatch):
    from agent.tms_runtime import platform_reports as service
    from tests.test_boyi_mcp_original_reports import PARAMS, provider

    provider(monkeypatch)
    args = {k: v for k, v in PARAMS.items() if k != "action"}
    data = {**service.read_report(PARAMS, timeout_sec=30), "request_id": "0" * 32}

    def consume(**values):
        return client._remote_result(types.CallToolResult(content=[], structuredContent={**data, **values}),
                                     reports.QUERY, args)

    assert consume().structuredContent == data
    for update in ({"rows": [{"status": 1, "other": 2}]}, {"account": "other"}, {"total": 2}, {"page": 2}):
        with pytest.raises(ValueError):
            consume(**update)
