"""Stdio callers only hand an owner a draft. Exercise the actual HTTP SDK and isolated MySQL."""
import asyncio
from dataclasses import replace
import json
import secrets
from uuid import uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.memory import create_connected_server_and_client_session as connected
import pytest

from agent.boyi_mcp import ToolProblem, order_draft as inbox
from agent.boyi_mcp.http import parse_grants
from agent.waybill_order.contract import OrderError
from scripts import boyi_mcp_draft_client as desktop
from scripts.boyi_mcp_workstation import private_session
from tests.test_boyi_mcp_server import HOST, PEER, PERSON, _app, _client, _grant
from tests.test_waybill_order_mysql import P, F, pytestmark, store  # noqa: F401
from tests.test_waybill_platform_link_mysql import repository  # noqa: F401
from tests.test_waybill_source_coverage_mysql import database, manual_repository  # noqa: F401

CARD = "演练甲 13800000000 虚构市样本区演练路8号\n样品2件 10公斤 0.2方 送货上门"
OWNER = replace(P, person_id=PERSON)


def setup(store):
    key = secrets.token_urlsafe(32)
    binding = dict(_grant(key), platforms=["ronghui", "yunda", "best"], tools=sorted(inbox.NAMES))
    app = _app(key, binding=binding)
    app.state.boyi_mcp.identities.cursor = store.cursor
    app.state.access = replace(app.state.access, console={"waybill.write": "operate", "plugins.execute": "operate"})
    return app, key, binding


def test_verified_owner_handoff_and_no_business_dispatch(store):  # noqa: F811
    async def run():
        app, key, binding = setup(store)
        for invalid in ({"tools": [inbox.CREATE]}, {"tools": [inbox.STATUS]}, {"platforms": ["best"]},
                        {"tools": [*inbox.NAMES, "query_tracking"]}):
            with pytest.raises(ValueError):
                parse_grants(json.dumps([{**binding, **invalid}]))
        async with _client(app, key) as client:
            async with streamable_http_client(f"https://{HOST}/mcp", http_client=client) as (rx, tx, _):
                async with ClientSession(rx, tx) as session:
                    await session.initialize()
                    tools = {t.name: t for t in (await session.list_tools()).tools}
                    assert set(tools) == inbox.NAMES
                    assert tools[inbox.STATUS].annotations.readOnlyHint
                    assert not tools[inbox.CREATE].annotations.readOnlyHint
                    ref = {"transfer_id": str(uuid4())}
                    args = dict(ref, message=CARD)
                    for bad in ({"confirm": True}, {"person_id": PERSON}, {"price": "1"}, {"platform": "best"},
                                {"message": CARD + " 代收货款"}, {"message": "收件人：演练甲"}, {"transfer_id": "1"}):
                        bad_call = await session.call_tool(inbox.CREATE, {**args, **bad})
                        assert bad_call.isError and "演练甲" not in str(bad_call)
                    for name in ("quote_live", "confirm", "create_waybill", "query_tracking"):
                        assert (await session.call_tool(name, {})).isError
                    assert (await session.call_tool(inbox.STATUS, ref)).structuredContent["status"] == "no_data"
                    assert not store.recent(OWNER)
                    for name, payload in [(inbox.CREATE, args), (inbox.CREATE, args), (inbox.STATUS, ref)]:
                        reply = await session.call_tool(name, payload)
                        assert not reply.isError, reply
                        data = reply.structuredContent
                        assert data["status"] == "draft_verified" and data["missing"] == ["发货人", "发货电话", "包装"]
                        assert data["review_path"] == "/ocr/boyi/frame#draft=" + data["order_id"]
                        assert not any(data[k] for k in ("issued_by_agent", "price_accepted", "submitted", "retry_allowed"))
                        assert not any(value in str(reply) for value in ("演练甲", "13800000000", "演练路", "样品"))
                    row, = store.recent(OWNER)
                    assert row == store.recent(replace(F, person_id=PERSON))[0]
                    assert not store.recent(P) and not store.find(P, data["order_id"])
                    assert row["id"] == data["order_id"] and row["version"] == 1
                    assert row["fields"]["remark"] == "送货上门" and "delivery_method" not in row["fields"]
                    assert not row.get("selected") and not row.get("quote") and row["phase"] == "draft"
                    assert (await session.call_tool(inbox.CREATE, dict(args, message=CARD.replace("2件", "3件")))).isError
                    row["fields"]["quantity_lines"] = "5"
                    saved = store.commit(OWNER, row, "save", str(uuid4()))
                    for name, payload in [(inbox.STATUS, ref), (inbox.CREATE, args)]:
                        reply = await session.call_tool(name, payload)
                        assert reply.structuredContent["status"] == "handed_over"
                    assert store.recent(OWNER) == [saved]
                    app.state.access = replace(app.state.access, console={"waybill.write": "view"})
                    assert not (await session.list_tools()).tools
                    assert (await session.call_tool(inbox.CREATE, dict(args, transfer_id=str(uuid4())))).isError
        app.state.business.invoke.assert_not_awaited()
    asyncio.run(run())


def test_other_clients_cannot_read_same_id_and_failed_read_is_not_no_data(store, monkeypatch):  # noqa: F811
    async def run():
        app, _, _ = setup(store)
        access = app.state.access
        box = inbox.Inbox(store, "source", 7, PERSON)
        ref = {"transfer_id": str(uuid4())}
        result = await box.execute(inbox.CREATE, dict(ref, message=CARD), access)
        assert result["status"] == "draft_verified"
        for alt in (replace(box, client_id="other"), replace(box, account_id=42)):
            assert (await alt.execute(inbox.STATUS, ref, access))["status"] == "no_data"
        with pytest.raises(ToolProblem):
            await box.execute(inbox.STATUS, ref, replace(access, person_id=str(uuid4())))
        with pytest.raises(ToolProblem):
            await box.execute("confirm", ref, access)

        def unavailable(*_):
            raise OrderError("unavailable")

        monkeypatch.setattr(store, "find", unavailable)
        with pytest.raises(OrderError):
            await box.execute(inbox.STATUS, ref, access)
    asyncio.run(run())


def test_actual_client_exact_catalog_before_sending_and_fixed_https_destination(store):  # noqa: F811
    async def run():
        app, key, _ = setup(store)
        app.state.boyi_mcp = replace(app.state.boyi_mcp, host=desktop.HOST)

        class Loopback(httpx.ASGITransport):
            async def handle_async_request(self, request):
                assert request.extensions["sni_hostname"] == desktop.CERTIFICATE
                assert request.headers["host"] == desktop.HOST and str(request.url) == "https://" + desktop.HOST + "/mcp"
                return await super().handle_async_request(request)

        def connect():
            return private_session(desktop.HOST, key, tls_name=desktop.CERTIFICATE,
                                   transport=Loopback(app=app, client=(PEER, 123)))

        async with connected(desktop.build_client(connect)) as client:
            assert {t.name for t in (await client.list_tools()).tools} == inbox.NAMES
            ref = {"transfer_id": str(uuid4())}
            for name, args in ((inbox.CREATE, dict(ref, message=CARD)), (inbox.STATUS, ref)):
                result = await client.call_tool(name, args)
                assert not result.isError and "演练甲" not in str(result) and key not in str(result)
                data = result.structuredContent
                assert data["status"] == "draft_verified"
                assert data["review_url"] == "https://boyi.homes/ocr/boyi/frame#draft=" + data["order_id"]
            grant_id, = app.state.boyi_mcp.grants
            current = app.state.boyi_mcp.grants[grant_id]
            app.state.boyi_mcp.grants[grant_id] = replace(current, tools=current.tools | {"query_tracking"})
            assert not (await client.list_tools()).tools
            blocked = await client.call_tool(inbox.CREATE, {"message": CARD, "transfer_id": str(uuid4())})
            assert blocked.isError and key not in str(blocked) and "演练甲" not in str(blocked)
            assert len(store.recent(OWNER)) == 1 and app.state.business.invoke.await_count == 0
    asyncio.run(run())
