"""Real V2 ZIP, authority, MySQL, local watch and MCP transport. No external platforms."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest

from agent.automation_plugins.developer_v2 import build_service_v2_package
from agent.boyi_mcp import ToolProblem, desk, native_orders, order_watch as orders, plugin_gate as gate, watch_store
from agent.boyi_mcp.http import parse_grants
from agent.send_waybills_business import WaybillQuerySource
from shared.waybill_source_coverage import WaybillSourceScope
from tests.direct_invocation_fixture import DirectFixture, direct_repository  # noqa: F401
from tests.test_direct_plugin_invocation_mysql import _install
from tests.test_boyi_mcp_plugin_bridge import _ACCESS
from tests.test_boyi_mcp_server import HOST, _app, _client, _grant
from tests.v32_acceptance.management_fixture import ManagementFixture

ROOT = Path(__file__).resolve().parents[1]
BILL = "R90000000001"
DRAFT = {
    "receiver_name": "虚构收件甲", "receiver_phone": "13800000000", "receiver_address": "测试区临时街道六号",
    "goods_name_lines": "模拟货物", "quantity_lines": "2", "weight_kg": "35.00", "volume_m3": "0.5",
}
SHIPPING = {"kind": "shipping", "platform": "ronghui", "funds": "zero", "receipt": "yes",
            "shipment": "in_transit", "printing": "not_requested"}


@pytest.fixture(scope="module")
def deployment(direct_repository):  # noqa: F811
    directory = ROOT / ".t" / ("transport-" + uuid4().hex[:8])
    directory.mkdir(parents=True)
    archive = directory / "desk.zip"
    build_service_v2_package(ROOT / "agent/service_v2_plugins/transport_desk_v2", archive)
    package = archive.read_bytes()
    factory = direct_repository._connection_factory
    with ManagementFixture(connection_factory=factory, runtime_root=directory / "runtime",
                           enable_directory_faults=False) as management:
        instance = _install(management, package)
        with DirectFixture(management, directory=directory / "ipc") as runtime:
            key = secrets.token_urlsafe(32)
            entry = management.catalog.require(instance)
            assert entry.package_sha256 == sha256(package).hexdigest()
            binding = {**_grant(key), "platforms": ["ronghui", "yunda"],
                       "tools": sorted(orders.NAMES | {"query_tracking", "query_waybill_print_status",
                                                      "print_waybill_once"}),
                       "projects": [{"instance": instance, "plugin": gate.DESK, "packages": [entry.package_sha256]}]}
            identity = next(iter(parse_grants(json.dumps([binding])).values()))
            policy = management.policy
            policy.identity_access = SimpleNamespace(account=lambda account: AUTH if account == 7 else None)
            yield SimpleNamespace(factory=factory, key=key, binding=binding, runtime=runtime, policy=policy,
                                  bridge=gate.Bridge(policy, identity))


AUTH = replace(_ACCESS, console={"business.query": "view", "waybill.write": "operate", "plugins.execute": "operate"})


def test_pinned_planner_uses_mcp_not_console_identity(deployment):
    state = deployment
    rows = [SHIPPING, {**SHIPPING, "funds": "due"}, {**SHIPPING, "funds": "unknown"}]
    sample = asyncio.run(state.bridge.invoke(gate.PLANNING, inputs={"packet": json.dumps(rows)}))
    assert sample.get("status") == "COMPLETED", (sample.get("status"), sample.get("error_code"))
    assert asyncio.run(desk.decisions(state.bridge, rows)) == ["first_copy", "human_funds", "verify_funds"]
    repository = state.runtime.service.repository
    installed = state.bridge.binding(gate.PLANNING).instance
    recent = repository.list_recent(installed)
    audited = repository.get(recent[0]["invocation_id"])
    assert recent[0]["source"] == "mcp" and audited["actor_id"] == gate.subject(state.bridge.grant)
    assert recent[0]["status"] == "COMPLETED"
    foreign = replace(state.bridge, grant=replace(state.bridge.grant, client_id="unrelated"))
    with pytest.raises(ToolProblem):
        asyncio.run(foreign.record(gate.PLANNING, recent[0]["invocation_id"]))


def _issued(day, **patch):
    return {**{key: DRAFT[key] for key in DRAFT if key not in {"weight_kg", "volume_m3"}},
            "waybill_no": BILL, "source_record_id": BILL, "open_date": day.isoformat(),
            "weight_volume": "实际重量 35 / 体积 0.50", "cod_amount": "0", "to_pay_amount": "0.00",
            "insurance_amount": "0", "receipt_required": "1", "status": "in_transit", **patch}


def _source(rows, *, day=None):
    day = day or native_orders.today()
    scope = WaybillSourceScope("ronghui", "ronghui:native-waybill", "test-scope", "sample-site")
    def sources(providers):
        assert providers == ["ronghui"]
        current = WaybillQuerySource(scope, lambda target_day: (list(rows), len(rows)) if target_day == day else None,
                                     lambda number: [dict(row) for row in rows if row["waybill_no"] == number])
        return ("sample-site",), lambda provider: current
    return sources


def test_end_to_end_issued_event_print_reservation_and_replay(deployment, monkeypatch):
    t = deployment
    source = []
    app = _app(t.key, binding=t.binding, plugin_policy=t.policy, connection_factory=t.factory,
               invocations=t.runtime.service, day_sources=_source(source),
               label_source_account="sample-site", label_printer_revision="b" * 32)
    app.state.access = AUTH
    app.state.boyi_mcp = replace(app.state.boyi_mcp, waybill_connection=t.factory)
    app.state.business.invoke = AsyncMock(return_value={
        "ok": True, "data": {"type": "ronghui_tms", "tracking_number": BILL, "route_rows": [],
                             "summary": {"route_count": 0, "status": "已开单"}}})
    machine = AsyncMock(return_value={"status": "queued", "spooler_accepted": True, "platform_log_verified": True})
    monkeypatch.setattr(orders.printing, "execute", machine)
    day = native_orders.today()
    target = {"platform": "ronghui", "order_id": str(uuid4())}

    async def run():
        async with _client(app, t.key) as client, streamable_http_client(
                f"https://{HOST}/mcp", http_client=client) as (reader, writer, _), ClientSession(reader, writer) as session:
            await session.initialize()
            catalog = {tool.name for tool in (await session.list_tools()).tools}
            assert orders.NAMES <= catalog

            async def call(name, args=target):
                result = await session.call_tool(name, args)
                assert not result.isError, result
                assert all(value not in result.content[0].text for value in (DRAFT["receiver_phone"], DRAFT["receiver_name"]))
                return result.structuredContent

            registered = await call(orders.REGISTER, {**target, "waybill": DRAFT})
            assert registered["status"] == "waiting" and registered["reason"] == "baseline"
            assert (await call(orders.FOLLOW))["next"] == "await_human_issue"
            machine.assert_not_awaited()
            assert (await session.call_tool(orders.PRINT, target)).isError
            assert (await session.call_tool(orders.FOLLOW, {**target, "price_accepted": True})).isError
            source.append(_issued(day))
            matched = await call(orders.FOLLOW)
            assert matched["status"] == "linked" and matched["waybill_no"] == BILL and matched["next"] == "first_copy"
            assert matched["tracking"]["data_status"] == "no_scans"
            assert not matched["issued_by_agent"]
            assert (await call(orders.PRINT))["status"] == "queued"
            assert (await call(orders.PRINT))["paper_confirmed"] is None
            assert (await call(orders.STATUS))["revision"] == 4
            again = await call(orders.FOLLOW)
            assert again["status"] == "queued" and again["tracking"]["waybill_no"] == BILL
            assert again["next"] == "track" and again["print_executed"] is True
            scope = {"platform": "ronghui", "day": day.isoformat()}
            assert (await call(orders.DAY, scope))["total"] == 1
            watches = await call(orders.LIST, scope)
            assert watches["total"] == 1 and watches["returned"] == 1
            assert watches["items"][0]["order_id"] == target["order_id"]
            assert watches["items"][0]["status"] == "queued"
            assert (await session.call_tool(orders.LIST, {**scope, "snapshot": "a" * 64})).isError
            assert (await session.call_tool(orders.LIST, {**scope, "page": 2})).isError
            machine.assert_awaited_once()
    asyncio.run(run())
    with t.factory() as connection, connection.cursor() as c:
        c.execute("SELECT * FROM mcp_transport_watches WHERE order_id=%s", (target["order_id"],))
        dumped = json.dumps(c.fetchone(), default=str, ensure_ascii=False)
        assert all(DRAFT[k] not in dumped for k in ("receiver_name", "receiver_phone", "receiver_address"))
        c.execute("SELECT state FROM mcp_transport_observations WHERE order_id=%s ORDER BY revision",
                  (target["order_id"],))
        assert [r["state"] for r in c.fetchall()] == ["waiting", "linked", "printing", "queued"]


def test_two_clients_and_concurrent_reservations(deployment):
    from concurrent.futures import ThreadPoolExecutor
    day, state = native_orders.today(), deployment
    snapshot = native_orders._collect("ronghui", day, *_source([])(["ronghui"]))
    order_id, owner = str(uuid4()), watch_store.owner(state.bridge.grant)
    draft = {**DRAFT, "goods_name_lines": "并发示例"}
    digest = native_orders.fingerprint("ronghui", day, draft)

    def attempt(client):
        try:
            return watch_store.register(state.factory, client, order_id, "ronghui", snapshot, digest, sorted(draft))
        except ToolProblem:
            return None
    with ThreadPoolExecutor(2) as pool:
        seen = list(pool.map(attempt, [owner, "b" * 64]))
    assert sum(bool(item) for item in seen) == 1
    first = next(item for item in seen if item)
    assert attempt(first["owner_hash"])["revision"] == 1
    linked = watch_store.transition(state.factory, first, "linked", "test", "R90000000002", "sample-site")

    def reserve(_):
        try:
            return watch_store.transition(state.factory, linked, "printing", "first_copy_reserved")
        except ToolProblem:
            return None
    with ThreadPoolExecutor(4) as pool:
        assert sum(bool(item) for item in pool.map(reserve, range(4))) == 1


def test_scan_admission_guard_uses_date_outcome_and_selection_across_clients(deployment):
    from datetime import datetime, timedelta, timezone

    from agent.orchestration.models import OrchestrationError
    from tests.test_boyi_mcp_plugin_bridge import grant

    now = datetime.now(timezone.utc)
    date = native_orders.today().isoformat()
    baseline = {"target_date": date, "selection_sha256": "d" * 64, "selection_count": 4,
                "observed_at": (now - timedelta(minutes=1)).isoformat(),
                "expires_at": (now + timedelta(minutes=5)).isoformat()}
    actor = gate.Bridge(deployment.policy, grant())._actor(gate.DISPATCH)
    with deployment.policy._repository.unit_of_work() as uow, uow.automation_plugins.cursor() as cursor:
        def check(**changes):
            actor.check_reservation(uow, {"_scan_preview_binding": {**baseline, **changes}})

        check()
        with pytest.raises(OrchestrationError):
            check(selection_count=0)
        with pytest.raises(OrchestrationError):
            check(expires_at=(now - timedelta(seconds=1)).isoformat())
        ref = str(uuid4())
        cursor.execute("""INSERT INTO automation_plugin_invocations
            (invocation_id,request_key_sha256,request_sha256,request_id,automation_id,plugin_id,operation,source,
             actor_id,owner_id,status,invocation_json,arguments_json,preview_invocation_id,started_at,updated_at)
            VALUES (%s,%s,%s,%s,%s,%s,'execute','mcp','other_agent',%s,'RUNNING','{}',%s,%s,
                    UTC_TIMESTAMP(6),UTC_TIMESTAMP(6))""",
                       (ref, sha256(ref.encode()).hexdigest(), "e" * 64, ref, actor.binding.instance, gate.SCAN,
                        ref, json.dumps({"_scan_preview_binding": baseline}), str(uuid4())))
        for status in ("RUNNING", "WRITE_OUTCOME_UNKNOWN", "FAILED", "COMPLETED"):
            cursor.execute("UPDATE automation_plugin_invocations SET status=%s WHERE invocation_id=%s", (status, ref))
            with pytest.raises(OrchestrationError):
                check(selection_sha256="f" * 64)
        cursor.execute("""UPDATE automation_plugin_invocations SET
                       result_json='{"meta":{"write_outcome":"WRITE_VERIFIED"}}' WHERE invocation_id=%s""", (ref,))
        with pytest.raises(OrchestrationError):
            check()
        check(selection_sha256="f" * 64)
        cursor.execute("""UPDATE automation_plugin_invocations SET status='FAILED',
                       result_json='{"meta":{"write_outcome":"NOT_APPLIED"}}' WHERE invocation_id=%s""", (ref,))
        check()


@pytest.mark.parametrize("interrupted", ["printing", "verify_print"])
def test_order_recovery_advances_only_from_verified_read(deployment, monkeypatch, interrupted):
    day, t = native_orders.today(), deployment
    snapshot = native_orders._collect("ronghui", day, *_source([])(["ronghui"]))
    order_id, owner = str(uuid4()), watch_store.owner(t.bridge.grant)
    draft = {**DRAFT, "goods_name_lines": "中断测试甲" if interrupted == "printing" else "中断测试乙"}
    digest = native_orders.fingerprint("ronghui", day, draft)
    record = watch_store.register(t.factory, owner, order_id, "ronghui", snapshot, digest, sorted(draft))
    number = "R90000000003" if interrupted == "printing" else "R90000000004"
    record = watch_store.transition(t.factory, record, "linked", "independent_detail", number, "sample-site")
    record = watch_store.transition(t.factory, record, "printing", "first_copy_reserved")
    if interrupted == "verify_print":
        record = watch_store.transition(t.factory, record, "verify_print", "first_copy_verify_print")
    app = _app(t.key, binding=t.binding, plugin_policy=t.policy, connection_factory=t.factory,
               invocations=t.runtime.service, day_sources=_source([]), label_source_account="sample-site")
    app.state.access = AUTH
    app.state.boyi_mcp = replace(app.state.boyi_mcp, waybill_connection=t.factory)
    app.state.business.invoke = AsyncMock(return_value={
        "ok": True, "data": {"type": "ronghui_tms", "tracking_number": number, "route_rows": [],
                             "summary": {"route_count": 0, "status": "已开单"}}})
    target = {"platform": "ronghui", "waybill_no": number}
    recovered = {**target, "status": "queued", "spooler_accepted": True, "platform_log_verified": True}
    reader = AsyncMock(side_effect=[{**target, "status": "not_requested"},
                                    {**recovered, "waybill_no": BILL}, recovered])
    monkeypatch.setattr(orders.printing, "execute", reader)

    async def run():
        from tests.test_boyi_mcp_batch import _session
        async with _session(app, t.key) as session:
            params = {"platform": "ronghui", "order_id": order_id}
            for expected in (interrupted, interrupted, "queued", "queued"):
                reply = await session.call_tool(orders.FOLLOW, params)
                assert not reply.isError and reply.structuredContent["status"] == expected
                assert reply.structuredContent["paper_confirmed"] is None
            assert reply.structuredContent["reason"] == "recovered_queued"
            assert reply.structuredContent["revision"] == record["revision"] + 1

    asyncio.run(run())
    assert reader.await_count == 3
    for call in reader.await_args_list:
        assert call.args == (orders.printing.READ, target)
        assert call.kwargs["order_ref"] == orders._print_ref(record)
