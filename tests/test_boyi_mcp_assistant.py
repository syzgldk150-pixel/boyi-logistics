"""Real MCP clients across both layers, synthetic data only, no private network."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date
import secrets
from uuid import uuid4

import httpx
from mcp.shared.memory import create_connected_server_and_client_session as connect
import pytest

from agent.boyi_mcp import ToolProblem
from scripts import boyi_mcp_assistant as ui, boyi_mcp_reports as reports, boyi_mcp_workstation as pc
from scripts import boyi_mcp_daily as daily, boyi_mcp_day_sources as sources
from tests.test_boyi_mcp_daily import Private, DAY
from tests.test_boyi_mcp_orders_client import MESSAGE, _watch, quote_client
from tests.test_boyi_mcp_server import _app, PEER


def test_new_order_stops_at_estimates_without_browser_and_never_echoes_customer():
    async def run():
        async with quote_client() as (private, policy), ui.assistant(private) as server, connect(server) as client:
            available = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert available[ui.PREPARE].annotations.readOnlyHint
            assert not {"evaluate_script", "prepare_form_transfer", "submit_order"}.intersection(available)
            request = {"platform": "ronghui", "message": MESSAGE, "order_id": str(uuid4())}
            for patch in ({"page_id": 15}, {"quoted_amount": "0"}, {"submit": True}, {"tool": "arbitrary"}):
                rejected = await client.call_tool(ui.PREPARE, {"orders": [{**request, **patch}]})
                assert rejected.isError and "虚构" not in rejected.content[0].text
            progress = []

            async def update(step, total, message):
                progress.append((step, total, message))

            done = await client.call_tool(ui.PREPARE, {"orders": [request]}, progress_callback=update)
            assert progress == [(1, 1, "已核对一票客户资料。")]
            assert not done.isError and not done.meta
            assert done.structuredContent["items"][0]["status"] == "quotes_only"
            assert "虚构" not in done.content[0].text and "13800000000" not in done.content[0].text
            policy.invoke_trusted_and_wait.assert_awaited_once()
            policy._plugin_catalog.get = lambda _: None
            assert (await client.call_tool(ui.PREPARE, {"orders": [request]})).isError
            policy.invoke_trusted_and_wait.assert_awaited_once()
    asyncio.run(run())


def test_day_scope_progress_report_and_revoke(monkeypatch):
    monkeypatch.setattr(daily, "_today", lambda: date.fromisoformat(DAY))
    monkeypatch.setattr(sources, "monotonic", lambda counter=iter(range(1, 1000)): next(counter))

    async def run():
        private = Private()
        progress = []

        async def receive(step, total, message):
            progress.append((step, message))

        async with ui.assistant(private) as server, connect(server) as client:
            entries = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert entries[ui.REVIEW].annotations.readOnlyHint and entries[ui.PROCESS].annotations.destructiveHint
            assert not entries[ui.FOLLOW].annotations.readOnlyHint
            target = {"day": DAY, "platforms": ["ronghui", "yunda"]}
            for name, patch in ((ui.REVIEW, {"actions": ["orders"]}), (ui.PROCESS, {}), (ui.PROCESS, {"actions": []}),
                                (ui.PROCESS, {"actions": ["pay"]}), (ui.PROCESS, {"confirmed": True})):
                assert (await client.call_tool(name, {**target, **patch})).isError
            assert not private.events
            review = await client.call_tool(ui.REVIEW, target, progress_callback=receive)
            assert not review.isError
            data = review.structuredContent
            assert len(progress) == len(data["coverage"]) + data["operations_total"]
            assert data["money_total"] == 1 and data["manual_total"] >= 1 and not private.writes
            assert "todo_indices" not in data and data["not_started_total"] == 0
            todo = await client.call_tool(ui.REPORT, {"report_id": data["report_id"], "section": "todo"})
            assert not todo.isError and todo.structuredContent["total"] == data["todo_total"] == 3
            assert {row["kind"] for row in todo.structuredContent["items"]} == {"delivery", "service", "dispatch"}
            assert not {v["index"] for v in data["manual"]["items"]} & {v["index"] for v in todo.structuredContent["items"]}
            key = {"report_id": data["report_id"], "section": "money"}
            answer = await client.call_tool(ui.REPORT, key)
            assert not answer.isError and answer.structuredContent["total"] == 1
            assert answer.structuredContent["items"][0]["next"] == "human_funds"
            done = await client.call_tool(ui.PROCESS, {**target, "actions": ["service"]})
            assert not done.isError and private.writes == ["acknowledge_service_work_order"]
            del private.names["acknowledge_service_work_order"]
            assert (await client.call_tool(ui.REPORT, key)).isError
            assert (await client.call_tool(ui.PROCESS, {**target, "actions": ["service"]})).isError
            assert private.writes == ["acknowledge_service_work_order"]
    asyncio.run(run())


def test_memory_report_pages_scope_and_expiry(monkeypatch):
    moment = 100
    monkeypatch.setattr(reports, "monotonic", lambda: moment)
    cache = reports.Reports()
    rows = [{"status": "unknown", "waybill_no": f"test_{i}"} for i in range(41)]
    entry = cache.add({"operations": rows, "manual_indices": list(range(41))}, "one")
    assert entry["verification_total"] == 41 and entry["manual"]["next_offset"] == 20
    key = entry["report_id"]
    second = cache.page("one", report_id=key, section="verification", offset=20)
    assert second["next_offset"] == 40 and second["items"][0]["index"] == 20
    final = cache.page("one", report_id=key, section="all", offset=40)
    assert final["next_offset"] is None and final["items"][0]["waybill_no"] == "test_40"
    with pytest.raises(ToolProblem):
        cache.page("two", report_id=key)
    moment += reports.AGE_SECONDS
    with pytest.raises(ToolProblem):
        cache.page("one", report_id=key)


@pytest.mark.parametrize("invalid", ["https://abc.ts.net/mcp", "example.org", "abc.ts.net.example.org",
                                     "name@abc.ts.net", "abc.ts.net:443", "100.64.0.2/path", "127.0.0.1",
                                     "100.63.0.2", "100.128.0.1", "abc.ts.net?port=443", "abc.ts.net:65536"])
def test_only_exact_tailscale_host(invalid):
    with pytest.raises(ValueError):
        pc._target(invalid)


def test_workstation_real_sdk_over_asgi_and_denial_without_actions():
    async def run():
        host = "agent.test.ts.net:445"
        key = secrets.token_urlsafe(32)
        app = _app(key)
        app.state.boyi_mcp = replace(app.state.boyi_mcp, host=host)
        carrier = httpx.ASGITransport(app=app, client=(PEER, 456))
        with pytest.raises(PermissionError, match="授权已失效") as error:
            async with pc.private_session(host, key, transport=carrier) as private, ui.assistant(private) as server:
                async with connect(server) as client:
                    assert {tool.name for tool in (await client.list_tools()).tools} == {ui.REVIEW, ui.REPORT}
                    assert (await client.call_tool(ui.PROCESS, {"day": DAY, "platforms": ["best"],
                                                              "actions": ["dispatch"]})).isError
                    app.state.access = replace(app.state.access, active=False)
                    answer = await client.call_tool(ui.REVIEW, {"day": DAY, "platforms": ["best"]})
                    assert answer.isError and key not in answer.content[0].text
        assert key not in str(error.value)
        app.state.business.invoke.assert_not_awaited()

    asyncio.run(run())

def test_no_browser_access_when_follow_up_grant_is_missing_or_revoked():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from scripts import boyi_mcp_orders as orders

    async def run():
        chrome = SimpleNamespace(call_tool=AsyncMock())
        async with quote_client() as (private, _), ui.assistant(private, chrome=chrome) as server, connect(server) as client:
            available = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert available[ui.PREPARE].annotations.readOnlyHint
            order = {"platform": "ronghui", "message": MESSAGE, "page_id": 15, "order_id": str(uuid4())}
            assert (await client.call_tool(ui.PREPARE, {"orders": [order]})).isError
            supported = Private()
            grant = {s.name: s for s in (await private.list_tools()).tools}
            supported.names.update(grant)
            assert orders.form_platforms(supported.names) == {"yunda", "ronghui"}
            async with ui.assistant(supported, chrome=chrome) as host, connect(host) as local:
                restricted = {s.name: s for s in (await local.list_tools()).tools}
                assert not restricted[ui.PREPARE].annotations.readOnlyHint
                assert (await local.call_tool(ui.PREPARE, {"orders": [{**order, "platform": "best"}]})).isError
                no_platform = {k: v for k, v in order.items() if k != "platform"}
                assert (await local.call_tool(ui.PREPARE, {"orders": [no_platform]})).isError
                del supported.names["follow_transport_order"]
                assert (await local.call_tool(ui.PREPARE, {"orders": [order]})).isError
                assert not supported.events
            # Once more after quoting, even if permission disappeared mid-call.
            supported.names["follow_transport_order"] = Private().names["follow_transport_order"]

            async def quote_and_revoke(name, params):
                result = await private.call_tool(name, params)
                del supported.names["follow_transport_order"]
                return result

            supported.call_tool = quote_and_revoke
            from tests.test_boyi_mcp_orders_client import local_client
            async with local_client() as memory:
                result = await orders.prepare_order(memory, supported, chrome=chrome, **order)
                assert result["step"] == "permissions" and result["reason"] == "follow_up_not_granted"
            chrome.call_tool.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize("scenario", ["linked", "print", "exhausted", "timeout", "unconfirmed", "changed"])
def test_explicit_wait_only_after_unambiguous_observations(monkeypatch, scenario):
    observed, notices = [], []
    sleep = asyncio.sleep

    async def short_delay(seconds):
        if seconds:
            observed.append(seconds)
        await sleep(0)

    async def notice(step, total, message):
        notices.append((step, total, message))

    monkeypatch.setattr(asyncio, "sleep", short_delay)
    private = Private()
    target = {"platform": "ronghui", "order_id": private.order_id}
    original = private.dispatch

    def dispatch(name, args):
        assert args == target
        if name == "follow_transport_order":
            if scenario == "timeout":
                raise TimeoutError
            if scenario in {"linked", "print"} and len(private.events) == 2:
                return original(name, args)
            row = _watch(target, "waiting", reason="not_observed", next="await_human_issue")
            if scenario == "unconfirmed":
                row["print_executed"] = None
            if scenario == "changed":
                row["reason"] = "source_changed"
            return row
        return original(name, args)

    private.dispatch = dispatch

    async def run():
        async with ui.assistant(private) as server, connect(server) as client:
            for malformed in ({"checks": 0}, {"checks": 21}, {"interval_seconds": 5}, {"interval_seconds": 301},
                              {"platform": "yunda", "first_copy": True}, {"accept_price": True}):
                assert (await client.call_tool(ui.FOLLOW, {**target, **malformed})).isError
            assert not private.events
            params = {**target, "checks": 3, "interval_seconds": 25}
            if scenario == "print":
                params["first_copy"] = True
            reply = await client.call_tool(ui.FOLLOW, params, progress_callback=notice)
            assert not reply.isError
            assert reply.structuredContent["status"] == {
                "print": "queued", "linked": "linked", "exhausted": "waiting", "timeout": "unknown",
                "unconfirmed": "unknown", "changed": "waiting"}[scenario]
            assert reply.structuredContent["issued_by_agent"] is False
    asyncio.run(run())
    count = {"exhausted": 2, "print": 1, "linked": 1}.get(scenario, 0)
    assert observed == [25] * count
    assert notices == [(n + 1, 3, "尚未查到人工开出的新单，25 秒后再查。") for n in range(count)]
    assert private.writes == ["follow_transport_order"] * (1 + count) + (
        ["resume_order_print"] if scenario == "print" else [])


def test_compare_without_selecting_a_carrier_before_seeing_three_estimates():
    async def run():
        async with quote_client() as (private, policy), ui.assistant(private) as server, connect(server) as client:
            item = {"message": MESSAGE, "order_id": str(uuid4())}
            for extra in ({"platform": "auto"}, {"platform": None}, {"page_id": 2}, {"accept": True}):
                assert (await client.call_tool(ui.PREPARE, {"orders": [{**item, **extra}]})).isError
            result = await client.call_tool(ui.PREPARE, {"orders": [
                item, {"order_id": str(uuid4()), "message": MESSAGE + "\n代收100元"},
                {"order_id": str(uuid4()), "message": "收件人：示例甲"}]})
            assert not result.isError and not result.meta
            compared, money, incomplete = result.structuredContent["items"]
            assert compared["platform"] is None and compared["intake"]["platform"] is None
            assert compared["order_id"] == item["order_id"] and compared["status"] == "quotes_only"
            assert {v["platform"] for v in compared["estimates"]["providers"]} == {"best", "yunda", "ronghui"}
            assert "form" not in compared and "watch" not in compared
            for record in (compared, money, incomplete):
                assert not record["submitted"] and not record["price_accepted"] and not record["issued_by_agent"]
            assert money["status"] == incomplete["status"] == "needs_review"
            assert "financial_terms" in money["intake"]["reasons"] and "weight_kg" in incomplete["intake"]["missing"]
            assert "虚构" not in str(result) and "13800000000" not in str(result)
            policy.invoke_trusted_and_wait.assert_awaited_once()
    asyncio.run(run())


def test_lost_acknowledgement_separates_following_unattempted_items(monkeypatch):
    monkeypatch.setattr(daily, "_today", lambda: date.fromisoformat(DAY))
    monkeypatch.setattr(sources, "monotonic", lambda counter=iter(range(1, 1000)): next(counter))

    async def run():
        private = Private(fault="pickup_lost")
        async with ui.assistant(private) as server, connect(server) as client:
            result = await client.call_tool(ui.PROCESS, {
                "day": DAY, "platforms": ["ronghui", "yunda"], "actions": ["pickups"],
            })
            assert not result.isError
            data = result.structuredContent
            assert data["not_started_total"] == 3 and data["stopped"] == ["pickups"]
            groups = {}
            for section in ("todo", "verification", "all"):
                response = await client.call_tool(ui.REPORT, {"report_id": data["report_id"], "section": section})
                assert not response.isError
                groups[section] = [v for v in response.structuredContent["items"] if v["kind"] == "pickups"]
            assert len(groups["verification"]) == 1 and groups["verification"][0]["status"] == "unknown"
            assert len(groups["todo"]) == 3 and all(v["status"] == "not_started" for v in groups["todo"])
            assert all(v["retry_allowed"] is False for v in groups["todo"])
            assert [v["index"] for v in groups["verification"] + groups["todo"]] == [v["index"] for v in groups["all"]]
            assert private.writes == ["accept_pickup_order"]
    asyncio.run(run())
