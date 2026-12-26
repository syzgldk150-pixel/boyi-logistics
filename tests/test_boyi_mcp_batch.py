"""Real in-memory private MCP requests. No platform, customer, printer or model."""
import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from agent.boyi_mcp import batch, delivery, printing
from agent.boyi_mcp.http import parse_grants
from agent.boyi_mcp.server import BATCH, STATION
from tests.test_boyi_mcp_printing import station  # noqa: F401
from tests.test_boyi_mcp_server import HOST, _app, _client, _grant, _station_app

_ALL = BATCH | STATION | {"query_tracking"}
_PRINT = "batch_print_waybill_once"
_STATUS = "batch_query_waybill_print_status"
_INSPECT = "batch_inspect_delivery_proof"
_PROCESS = "batch_process_delivery_proof"
_TRACK = "batch_query_tracking"
_A = {"waybill_no": "R90000000001"}
_B = {"waybill_no": "R90000000002"}
_C = {"waybill_no": "R90000000003"}


@asynccontextmanager
async def _session(app, key):
    async with _client(app, key) as client:
        async with streamable_http_client(f"https://{HOST}/mcp", http_client=client) as (rx, tx, _):
            async with ClientSession(rx, tx) as session:
                await session.initialize()
                yield session


def _tickets(*items, platform="ronghui"):
    return {"platform": platform, "items": list(items)}


@pytest.mark.parametrize("name", sorted(BATCH))
def test_batch_grants_require_corresponding_singles(name):
    grant = _grant(secrets.token_urlsafe(32))
    grant["platforms"] = ["ronghui"]
    required = batch.requires(name)
    for single in required:
        grant["tools"] = sorted({name} | required - {single})
        with pytest.raises(ValueError):
            parse_grants(json.dumps([grant]))
    grant["tools"] = sorted({name} | required)
    assert parse_grants(json.dumps([grant]))
    if name != _TRACK:
        with pytest.raises(ValueError):
            parse_grants(json.dumps([{**grant, "platforms": ["best"]}]))


def test_batch_catalog_intersects_station_services_and_permissions():
    async def run():
        key = secrets.token_urlsafe(32)
        app = _station_app(key, tools=_ALL)
        async with _session(app, key) as session:
            tools = (await session.list_tools()).tools
            assert {t.name for t in tools} == _ALL
            for tool in tools:
                if tool.name not in BATCH:
                    continue
                props = tool.inputSchema["properties"]
                assert set(props["platform"]["enum"]) == ({"ronghui", "best", "yunda"} if tool.name == _TRACK
                                                         else {"ronghui"})
                write = tool.name in {_PRINT, _PROCESS}
                assert tool.annotations.readOnlyHint is not write
                assert tool.annotations.idempotentHint is not write
                assert tool.annotations.destructiveHint is write
                assert tool.annotations.openWorldHint
                assert props["items"]["maxItems"] == (5 if write else 10)
                assert props["items"]["items"]["additionalProperties"] is False

        app = _station_app(key, tools=_ALL, label_printer_revision="")
        app.state.access = replace(app.state.access, console={"driver.delivery": "view", "waybill.write": "operate"})
        async with _session(app, key) as session:
            assert {t.name for t in (await session.list_tools()).tools} & BATCH == {_TRACK, _INSPECT, _STATUS}
            for name in (_PRINT, _PROCESS):
                assert (await session.call_tool(name, _tickets(_A))).structuredContent["code"] == "NOT_ALLOWED"

        app = _station_app(key, tools=_ALL - BATCH)
        async with _session(app, key) as session:
            for name in BATCH:
                assert (await session.call_tool(name, _tickets(_A))).structuredContent["code"] == "NOT_ALLOWED"
    asyncio.run(run())


def test_whole_list_checked_before_dispatch(monkeypatch):
    adapter = AsyncMock()
    monkeypatch.setattr(printing, "execute", adapter)
    monkeypatch.setattr(delivery, "execute", adapter)
    ref = "a" * 64
    proof = {**_A, "proof_ref": ref}

    async def run():
        key = secrets.token_urlsafe(32)
        app = _station_app(key, tools=_ALL)
        invalid = [(_PRINT, _tickets()), (_PRINT, _tickets(*[_A] * 6)), (_PRINT, _tickets(_A, _A)),
                   (_PRINT, _tickets(_A, {"waybill_no": _A["waybill_no"].lower()})),
                   (_PRINT, _tickets(_A, {"waybill_no": "R900000000020001"})),
                   (_PRINT, _tickets(_A, {"waybill_no": "Y1234"})), (_PRINT, _tickets(_A, platform="best")),
                   (_PRINT, {**_tickets(_A), "confirm": True}), (_PROCESS, _tickets(proof, _B)),
                   (_PROCESS, _tickets(proof, {**_B, "proof_ref": ref})),
                   (_PROCESS, _tickets(proof, {**_B, "proof_ref": "f" * 64 + "\n"})),
                   (_PROCESS, _tickets(proof, {**_A, "proof_ref": "f" * 64})),
                   (_TRACK, _tickets(_A, {"waybill_no": "8200000001"})),
                   (_TRACK, _tickets(*[_A] * 11))]
        for field in ("pay", "price", "cash", "account_id", "client_id", "actor_id", "platform", "operation",
                      "printer", "sign_image", "receipt_image", "force", "confirm", "proof_ref"):
            invalid.append((_PRINT, _tickets(_A, {**_B, field: "不得回显"})))
        async with _session(app, key) as session:
            for name, args in invalid:
                result = await session.call_tool(name, args)
                assert result.isError and result.structuredContent["executed"] is False
                assert "不得回显" not in result.content[0].text
        adapter.assert_not_awaited()
        app.state.business.invoke.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize("platform,kind,first", [
    ("ronghui", "ronghui_tms", "R90000000001"), ("best", "best", "8200000001"), ("yunda", "yunda", "9100000001"),
])
def test_tracking_uses_single_projection_and_keeps_failure_separate(platform, kind, first):
    async def run():
        key = secrets.token_urlsafe(32)
        binding = {**_grant(key), "platforms": [platform], "tools": ["query_tracking", _TRACK]}
        app = _app(key, binding=binding)
        bills = [first[:-1] + str(n) for n in (1, 2, 3)]

        async def track(operation, params, **kwargs):
            assert operation == "tracking_query" and params["provider"] == platform
            assert params["decrypt_masked"] is False and kwargs["principal"]["actor_id"] == "7"
            number = params["tracking_number"]
            if number == bills[1]:
                raise RuntimeError("不得回显")
            rows = [{"scan_type": "签收", "name": "不得回显"}] if number == first else []
            return {"ok": True, "data": {"type": kind, "tracking_number": number, "found": bool(rows),
                                         "summary": {"route_count": len(rows)}, "route_rows": rows}}

        app.state.business.invoke.side_effect = track
        async with _session(app, key) as session:
            args = _tickets(*[{"waybill_no": no} for no in bills], platform=platform)
            wrong = "yunda" if platform != "yunda" else "best"
            assert (await session.call_tool(_TRACK, {**args, "platform": wrong})).isError
            result = await session.call_tool(_TRACK, args)
            assert not result.isError and "不得回显" not in result.content[0].text
            payload = result.structuredContent
            assert payload["status"] == "partial" and payload["total"] == payload["attempted"] == 3
            rows = payload["results"]
            assert [r["waybill_no"] for r in rows] == bills
            assert rows[0]["scans"][0]["status"] == "签收"
            assert rows[1]["status"] == "read_failed" and "scan_count" not in rows[1]
            assert rows[2]["data_status"] == "no_data" and rows[2]["scan_count"] == 0
        assert app.state.business.invoke.await_count == 3
    asyncio.run(run())


def test_first_print_reuses_single_journal_and_readback(station):  # noqa: F811
    async def run():
        key = secrets.token_urlsafe(32)
        app = _station_app(key, tools=_ALL, invocations=station.kwargs["invocations"],
                           label_source_account=station.kwargs["label_source_account"])
        app.state.boyi_mcp = replace(app.state.boyi_mcp, waybill_connection=station.kwargs["waybill_connection"])
        async with _session(app, key) as session:
            payload = (await session.call_tool(_PRINT, _tickets(_A, _B))).structuredContent
            assert payload["status"] == "partial"
            queued, blocked = payload["results"]
            assert queued["status"] == "queued" and queued["platform_log_verified"] is True
            assert queued["paper_confirmed"] is None and blocked["status"] == "blocked"
            one = (await session.call_tool(printing.WRITE, {"platform": "ronghui", **_A})).structuredContent
            assert one["status"] == "queued"
            history = (await session.call_tool(_STATUS, _tickets(_A))).structuredContent
            assert history["results"] == [queued]
        station.spool.assert_called_once()
        station.log.assert_called_once()
        assert station.fetch.call_args.kwargs["require_zero_amounts"] is True
        invocation, = station.journal.by_id.values()
        assert invocation["arguments_json"]["requested_by"] == "7"
        assert invocation["arguments_json"]["client_id"] == "test"
    asyncio.run(run())


def test_inspect_returns_only_ready_ref_then_processes_exact_ticket(monkeypatch):
    from tests.test_boyi_mcp_delivery import evidence

    proof = {**evidence(), "tracking_number": _A["waybill_no"]}
    monkeypatch.setattr(delivery, "_read", lambda db, no: proof if no == _A["waybill_no"] else None)
    saved = []

    def claim(db, number, reference, actor):
        saved.append((number, reference, actor))
        return {**proof, "receipt_image": b"fixture"}

    async def sign(db, invocations, operation, job, *, strict_release):
        assert strict_release is True
        assert operation == "sign" and job["tracking_number"] == _A["waybill_no"]
        proof.update(state="signed", sign_verified=True, receipt_verified=True)
        return {"verified": True, "signed": True, "state": "signed", "received": True}

    monkeypatch.setattr(delivery, "_claim", claim)
    monkeypatch.setattr(delivery.driver_worker, "execute_reserved", sign)

    async def run():
        key = secrets.token_urlsafe(32)
        app = _station_app(key, tools=_ALL)
        async with _session(app, key) as session:
            rows = (await session.call_tool(_INSPECT, _tickets(_A, _B))).structuredContent["results"]
            assert rows[0]["proof_state"] == "ready" and rows[0]["proof_ref"] == delivery._reference(proof)
            assert rows[1]["status"] == "no_linked_proof" and "proof_ref" not in rows[1]
            args = _tickets({**_A, "proof_ref": rows[0]["proof_ref"]})
            result = (await session.call_tool(_PROCESS, args)).structuredContent
            assert result["status"] == "completed" and result["results"][0]["status"] == "verified"
            assert result["results"][0]["receipt_verified"] and "proof_ref" not in result["results"][0]
            assert saved == [(_A["waybill_no"], rows[0]["proof_ref"], "mcp:7")]
    asyncio.run(run())


@pytest.mark.parametrize("failure", ["pending", "unknown", "exception", "mismatch", "invalid", "revoked", "rebound", "lost_query"])
def test_uncertainty_or_authorization_change_stops_next_write(monkeypatch, failure):
    key = secrets.token_urlsafe(32)
    app = _station_app(key, tools=_ALL)

    async def write(name, item, **kwargs):
        assert name == printing.WRITE and item == {**_A, "platform": "ronghui"}
        if failure == "exception":
            raise TimeoutError("不得回显")
        if failure == "mismatch":
            return {**printing._verified(), **_B}
        if failure == "invalid":
            return {"status": "unrecognized"}
        if failure in {"pending", "unknown"}:
            return printing._outcome(failure, None, False, "请核查")
        change = {"revoked": {"console": {"waybill.write": "view"}}, "rebound": {"person_id": "other"},
                  "lost_query": {"agent": {}}}
        app.state.access = replace(app.state.access, **change[failure])
        return printing._verified()

    adapter = AsyncMock(side_effect=write)
    monkeypatch.setattr(printing, "execute", adapter)

    async def run():
        async with _session(app, key) as session:
            await session.list_tools()  # Cache SDK response schemas before revoking the test grant.
            reply = await session.call_tool(_PRINT, _tickets(_A, _B, _C))
            assert not reply.isError and "不得回显" not in reply.content[0].text
            payload = reply.structuredContent
            assert payload["status"] == "stopped" and payload["attempted"] == 1 and payload["total"] == 3
            assert not payload["retry_allowed"]
            first, *rest = payload["results"]
            if failure in {"pending", "unknown", "exception", "mismatch", "invalid"}:
                assert payload["stop_reason"] == "outcome_unknown" and first["executed"] is None
            else:
                assert payload["stop_reason"] == "authorization_unavailable" and first["status"] == "queued"
            assert [r["waybill_no"] for r in rest] == [_B["waybill_no"], _C["waybill_no"]]
            assert all(row["status"] == "not_started" and row["executed"] is False for row in rest)
            adapter.assert_awaited_once()
    asyncio.run(run())


def test_time_budget_is_shared_and_read_timeout_is_not_empty_data(monkeypatch):
    async def run():
        async def slow(*args):
            await asyncio.sleep(10)

        monkeypatch.setattr(batch, "_BATCH_SECONDS", 0.03)
        invoke = AsyncMock(side_effect=slow)
        result = await batch.execute(_TRACK, _tickets(_A, _B), authorize=AsyncMock(return_value=True), invoke=invoke)
        assert result["stop_reason"] == "budget" and result["attempted"] == 1
        assert [r["status"] for r in result["results"]] == ["read_failed", "not_started"]
        assert "scan_count" not in result["results"][0]
        invoke.assert_awaited_once()
        invoke.reset_mock()
        result = await batch.execute(_PRINT, _tickets(_A), authorize=AsyncMock(return_value=True), invoke=invoke)
        assert result["stop_reason"] == "budget" and result["attempted"] == 0
        invoke.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize("cancel", [True, False])
def test_write_drains_before_timeout_or_cancel_and_never_starts_another(monkeypatch, cancel):
    async def run():
        started, finished = asyncio.Event(), asyncio.Event()

        async def slow(*args):
            started.set()
            await asyncio.sleep(0.04)
            finished.set()
            return printing._verified()

        monkeypatch.setattr(batch, "_WRITE_SECONDS", 1 if cancel else 0.01)
        invoke = AsyncMock(side_effect=slow)
        task = asyncio.create_task(batch.execute(_PRINT, _tickets(_A, _B),
                                                 authorize=AsyncMock(return_value=True), invoke=invoke))
        await started.wait()
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await task
            assert result["stop_reason"] == "outcome_unknown" and result["attempted"] == 1
            assert result["results"][0]["executed"] is None
        assert finished.is_set()
        invoke.assert_awaited_once()
    asyncio.run(run())
