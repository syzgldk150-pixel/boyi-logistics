"""Cross-platform plans through the actual stateless MCP transport, using synthetic tickets."""
import asyncio
import json
import secrets
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest

from agent.boyi_mcp import fulfillment, workflow
from agent.boyi_mcp.http import parse_grants
from agent.boyi_mcp.server import LIVE
from tests.test_boyi_mcp_batch import _session
from tests.test_boyi_mcp_server import _app, _grant

NAME = workflow.NAME
A = {"platform": "best", "waybill_no": "8200000001"}
B = {"platform": "ronghui", "waybill_no": "R90000000001"}
C = {"platform": "yunda", "waybill_no": "1000000000001"}
PHOTO = "query_delivery_photos"
SCOPE = {"direction": "send", "date_from": "2026-12-01", "date_to": "2026-12-07"}


def _make(tools=LIVE | {NAME}, platforms=("best", "ronghui", "yunda"), **kwargs):
    key = secrets.token_urlsafe(32)
    app = _app(key, binding=dict(_grant(key), platforms=list(platforms), tools=list(tools)), **kwargs)
    app.state.business.invoke.side_effect = _read
    return key, app


def _read(operation, params, **kwargs):
    if operation == "tracking_query":
        assert params["decrypt_masked"] is False
        platform = params["provider"]
        data = {"type": "ronghui_tms" if platform == "ronghui" else platform, "found": True,
                "tracking_number": params["tracking_number"], "summary": {"route_count": 1},
                "route_rows": [{"scan_type": "签收", "name": "不得外泄"}]}
    elif operation == "waybill-photos":
        data = {**params, "sign_photos": ["不得外泄"], "receipt_photos": []}
    elif operation == "receipts-query":
        data = {"complete": True, "rows": [], "pagination": {"page": 1, "page_size": 20, "total": 0}}
    else:
        raise AssertionError
    return {"ok": True, "data": data}


def _run(key, app, items):
    async def request():
        async with _session(app, key) as session:
            await session.list_tools()
            return await session.call_tool(NAME, {"items": items})
    return asyncio.run(request())


def test_plan_only_shows_granted_tools_and_carriers():
    key, app = _make({"query_tracking", NAME, PHOTO}, ("best", "ronghui"))

    async def run():
        async with _session(app, key) as session:
            listing = {t.name: t for t in (await session.list_tools()).tools}
            assert set(listing) == {"query_tracking", PHOTO, NAME}
            assert listing[NAME].annotations.readOnlyHint
            choices = listing[NAME].inputSchema["properties"]["items"]["items"]["oneOf"]
            variants = {x["properties"]["platform"]["const"]: x["properties"] for x in choices}
            assert set(variants) == {"best", "ronghui"} and "checks" not in variants["best"]
            assert variants["ronghui"]["checks"]["items"]["enum"] == [PHOTO]
    asyncio.run(run())
    assert _run(key, app, [A, C]).isError
    assert _run(key, app, [A, dict(B, checks=["query_receipts"], receipt=SCOPE)]).isError
    app.state.business.invoke.assert_not_awaited()
    with pytest.raises(ValueError):
        parse_grants(json.dumps([dict(_grant(key), tools=[NAME])]))


@pytest.mark.parametrize("bad", [
    dict(B, checks=["process_delivery_proof"]), dict(A, checks=[PHOTO]), dict(B, checks=[PHOTO, PHOTO]),
    dict(C, checks=["query_receipts"], receipt=dict(SCOPE, direction="receive")), dict(B, receipt=SCOPE),
    dict(B, checks=["query_receipts"]), dict(B, checks=["query_receipts"], receipt=dict(SCOPE, date_to="2026-12-08")),
    dict(B, waybill_no="BOGUS"), dict(B, money=0), dict(B, checks=["archive_verified_receipt"]),
    dict(B, checks=["process_driver_print_job"]), dict(B, checks=["submit_order"]), dict(A),
])
def test_entire_plan_rejected_before_first_query(bad):
    key, app = _make()
    assert _run(key, app, [A, bad]).isError
    app.state.business.invoke.assert_not_awaited()


def test_budget_and_duplicate_identity():
    key, app = _make()
    large = [dict(B, waybill_no=f"R9000000000{i}", checks=[PHOTO]) for i in range(8)]
    for jobs in (large, [B, dict(B, waybill_no=B["waybill_no"].lower())], [A] * 9):
        assert _run(key, app, jobs).isError
    app.state.business.invoke.assert_not_awaited()


def test_multi_platform_single_request_partial_and_no_fallback():
    key, app = _make()
    jobs = [A, dict(B, checks=["query_receipts", PHOTO], receipt=SCOPE), dict(C, checks=[PHOTO])]
    result = _run(key, app, jobs)
    assert not result.isError
    data = result.structuredContent
    assert data["writes"] == 0 and data["status"] == "partial" and data["attempted_steps"] == 5
    assert [[s["status"] for s in row["steps"]] for row in data["results"]] == [
        ["read"], ["read", "no_data", "not_started"], ["read", "read"]]
    assert [c.args[0] for c in app.state.business.invoke.await_args_list] == [
        "tracking_query", "tracking_query", "receipts-query", "tracking_query", "waybill-photos"]
    assert "不得外泄" not in str(result)


@pytest.mark.parametrize("failure", ["wrong_ticket", "timeout", "upstream", "lost_access", "budget"])
def test_abort_scope(monkeypatch, failure):
    key, app = _make()
    if failure == "budget":
        monkeypatch.setattr(workflow, "_MAX_SECONDS", -1)

    def response(op, params, **kwargs):
        data = _read(op, params)
        if params.get("provider") == "ronghui":
            if failure == "wrong_ticket":
                data["data"]["tracking_number"] = "8200000001"
            elif failure == "timeout":
                raise TimeoutError("不得外泄")
            elif failure == "upstream":
                raise RuntimeError("不得外泄")
            elif failure == "lost_access":
                app.state.access = replace(app.state.access, active=False)
        return data

    app.state.business.invoke.side_effect = response
    result = _run(key, app, [dict(B, checks=[PHOTO]), A])
    assert not result.isError and "不得外泄" not in str(result)
    data = result.structuredContent
    assert data["results"][0]["steps"][1]["status"] == "not_started"
    if failure in ("budget", "lost_access"):
        assert data["status"] == "stopped" and data["attempted_steps"] == int(failure == "lost_access")
        assert data["results"][1]["steps"][0]["status"] == "not_started"
    else:
        assert data["status"] == "partial" and data["attempted_steps"] == 2
        assert data["results"][1]["steps"][0]["status"] == "read"


def test_station_permissions_checked_per_step_and_no_writes(monkeypatch):
    key, app = _make(tools=LIVE | {NAME} | fulfillment.READ | fulfillment.WRITE, invocations=Mock(),
                     connection_factory=Mock())
    app.state.access = replace(app.state.access, console={"driver.delivery": "operate", "receipt.share": "operate"})
    invoke = AsyncMock(return_value={**B, "status": "read", "executed": False})
    monkeypatch.setattr(fulfillment, "execute", invoke)

    async def run():
        async with _session(app, key) as session:
            listing = {t.name: t for t in (await session.list_tools()).tools}
            assert not (fulfillment.ARCHIVE_TOOLS & listing.keys())  # No NAS.
            assert listing[fulfillment.PROCESS].annotations.destructiveHint
            arguments = {"items": [dict(B, checks=[fulfillment.SCANS])]}
            ok = (await session.call_tool(NAME, arguments)).structuredContent
            assert ok["status"] == "completed" and ok["attempted_steps"] == 2
            assert invoke.await_count == 1 and invoke.await_args.args == (fulfillment.SCANS, B)
            assert (await session.call_tool(NAME, {"items": [dict(B, checks=[fulfillment.PROCESS])]})).isError
            original = app.state.business.invoke.side_effect

            def revoke(*args, **kwargs):
                app.state.access = replace(app.state.access, console={})
                return original(*args, **kwargs)

            app.state.business.invoke.side_effect = revoke
            stopped = (await session.call_tool(NAME, arguments)).structuredContent
            assert stopped["stop_reason"] == "authorization_unavailable" and stopped["attempted_steps"] == 1
            assert invoke.await_count == 1
    asyncio.run(run())


@pytest.mark.parametrize("write,dependency", fulfillment.WRITE_STATUS.items())
def test_no_write_grant_without_read_or_station_scope(write, dependency):
    raw = _grant(secrets.token_urlsafe(32))
    for platform, names in (("ronghui", [write]), ("best", [write, dependency])):
        with pytest.raises(ValueError):
            parse_grants(json.dumps([dict(raw, platforms=[platform], tools=names)]))


def test_archive_injection_and_scope(monkeypatch):
    store = Mock()
    key, app = _make(tools=fulfillment.ARCHIVE_TOOLS, invocations=Mock(), connection_factory=Mock(),
                     receipt_archive_store=store)
    invoke = AsyncMock(return_value={**B, "status": "archived"})
    monkeypatch.setattr(fulfillment, "execute", invoke)

    async def run():
        async with _session(app, key) as session:
            for permissions, names in [
                ({"driver.delivery": "operate"}, set()),
                ({"receipt.share": "operate"}, set()),
                ({"driver.delivery": "operate", "receipt.share": "view"}, {fulfillment.ARCHIVE_INSPECT}),
                ({"driver.delivery": "operate", "receipt.share": "operate"}, fulfillment.ARCHIVE_TOOLS),
            ]:
                app.state.access = replace(app.state.access, console=permissions)
                assert {t.name for t in (await session.list_tools()).tools} == names
            assert (await session.call_tool(fulfillment.ARCHIVE, B)).isError
            result = await session.call_tool(fulfillment.ARCHIVE, dict(B, archive_ref="a" * 64))
            assert not result.isError
            invoke.assert_awaited_once()
            assert invoke.await_args.kwargs["receipt_archive_store"] is store
    asyncio.run(run())


@pytest.mark.parametrize("status,expected", [("no_linked_proof", "no_data"), ("unknown", "read_failed")])
def test_missing_driver_evidence_stops_this_ticket(monkeypatch, status, expected):
    key, app = _make(tools=LIVE | {NAME, fulfillment.EVIDENCE}, invocations=Mock(), connection_factory=Mock())
    app.state.access = replace(app.state.access, console={"driver.delivery": "view"})
    monkeypatch.setattr(fulfillment, "execute", AsyncMock(return_value={**B, "status": status, "executed": False}))
    data = _run(key, app, [dict(B, checks=[fulfillment.EVIDENCE, PHOTO]), A]).structuredContent
    assert data["status"] == "partial" and data["attempted_steps"] == 3
    assert [s["status"] for s in data["results"][0]["steps"]] == ["read", expected, "not_started"]
    assert data["results"][1]["steps"][0]["status"] == "read"


def test_private_estimate_projection_uses_session_actor_and_single_provider():
    from agent.boyi_mcp import quote_read
    from tests.test_boyi_mcp_quote_read import _ACCESS, _ARGS, _row
    from tests.test_boyi_mcp_server import PERSON

    journal = Mock()
    journal.repository.get.return_value = _row()

    async def read(*, operation, handler):
        return await handler()

    journal.call_read = AsyncMock(side_effect=read)
    key = secrets.token_urlsafe(32)
    binding = dict(_grant(key), account_id=17, tools=[quote_read.NAME], platforms=["yunda"])
    app = _app(key, binding=binding, invocations=journal)
    app.state.boyi_mcp.identities.account = lambda n: app.state.access if n == 17 else None
    app.state.access = replace(_ACCESS, person_id=PERSON)

    async def run():
        async with _session(app, key) as session:
            tool, = (await session.list_tools()).tools
            assert tool.name == quote_read.NAME and tool.annotations.readOnlyHint
            assert tool.inputSchema["properties"]["platform"]["enum"] == ["yunda"]
            assert (await session.call_tool(tool.name, dict(_ARGS, platform="best"))).isError
            journal.repository.get.assert_not_called()
            result = (await session.call_tool(tool.name, _ARGS)).structuredContent
            assert result["status"] == "historical_estimate" and result["price_accepted"] is False
            app.state.access = replace(app.state.access, console={})
            assert (await session.call_tool(tool.name, _ARGS)).isError
            journal.repository.get.assert_called_once()
    asyncio.run(run())


def test_receipt_cross_check_has_no_approval_authority():
    from agent.boyi_mcp import receipt_review as review
    from tests.test_boyi_mcp_receipt_review import _ORDER, _source
    key, app = _make(tools=review.REQUIRES | {review.NAME})
    app.state.access = replace(app.state.access, console={"business.query": "view"})
    app.state.business.invoke = _source().invoke

    async def run():
        async with _session(app, key) as session:
            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert tools[review.NAME].annotations.readOnlyHint and "receipts-audit" not in tools
            assert (await session.call_tool(review.NAME, dict(_ORDER, result="passed"))).isError
            data = (await session.call_tool(review.NAME, _ORDER)).structuredContent
            assert data["status"] == "cross_checked" and data["approval_submitted"] is False
            assert [c.args[0] for c in app.state.business.invoke.await_args_list] == ["receipts-query", "waybill-photos"]
    asyncio.run(run())


def test_private_reader_capabilities_cannot_be_exchanged_or_promoted():
    from agent.boyi_mcp.http import ReadOnlyBusiness

    for cases in (False, True):
        service = Mock(invoke=AsyncMock())
        bridge = ReadOnlyBusiness(service, service_queries=cases)
        wrong_reader = "tracking_query" if cases else "customer-service-detail"
        for operation in (wrong_reader, "customer-service-reply", "receipts-audit", "platform-waybill-print-log",
                          "approve_price", "transfer_money", "confirm_waybill"):
            with pytest.raises(PermissionError):
                asyncio.run(bridge.invoke(operation, {}))
        service.invoke.assert_not_called()
