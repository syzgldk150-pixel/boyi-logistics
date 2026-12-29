"""Actual localhost HTTP across chat/Console, capability, route and dispatcher.

External TMS I/O alone is replaced by a controlled provider fixture. This is
transport/boundary evidence, not a claim that a production TMS query was run.
"""
import asyncio
import socket
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from agent.direct_readers import invoke_registered_reader
from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.tms_runtime.direct_execution import call_blocking
from agent.orchestration.models import Actor, ActorType
from agent.tool_registry import ToolRegistry
from agent.tms_runtime import dispatch, routes
from agent.tms_runtime.direct_business import DirectBusinessService
from console.services.agent_api import AgentApiServiceMixin
from console.services.business_calls import call_business
from shared.mcp_business import BUSINESS_PREFIX
from shared.mcp_execution import active_tools
from shared.service_identity import ConsoleIdentityError, ConsoleIdentityVerifier
from tools import query_tool, tms_tool, track_waybill_tool


@pytest.fixture
def business_http(monkeypatch):
    signing = str(uuid4())
    monkeypatch.setenv("CONSOLE_AGENT_SIGNING_SECRET", signing)
    verifier = ConsoleIdentityVerifier(signing)
    registry = ToolRegistry()
    service = DirectBusinessService(registry=registry, invocation_service=DirectPluginInvocationService(object(), SimpleNamespace(), None, release_hold_provider=lambda: False))
    routes.bind_direct_business_service(service)
    app = FastAPI()
    @app.middleware("http")
    async def isolated_principal(request, call_next):
        if request.url.path.startswith(BUSINESS_PREFIX):
            try:
                request.state.console_principal = verifier.verify(
                    headers=request.headers, method=request.method, request_target=request.url.path,
                    body=await request.body(),
                )
            except ConsoleIdentityError:
                return JSONResponse({"ok": False}, status_code=403)
        if request.url.path.startswith("/internal/v1/business/"):
            request.state.console_principal = {"actor_id": "isolated-admin", "roles": ["super_admin"]}
        return await call_next(request)
    app.include_router(routes.router)
    app.include_router(routes.router, prefix="/internal/v1")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    calls = []
    def provider(params):
        calls.append(params)
        if params.get("bill_codes") == ["R00000000005"]:
            return [{"tracking_number": "R00000000005", "recipient_name": "示例收件人", "recipient_phone": "00000000005",
                     "destination_station": "示例新站", "settlement_weight": 12.5, "recipient_address": "示例地址",
                     "package_type": "托盘"}]
        if "bill_codes" in params:
            return [{"waybill_no": code, "status": "fixture-status"} for code in params["bill_codes"]]
        result = {"type": "waybill", "waybill_no": params["tracking_number"]}
        if params["tracking_number"] in {"R12345678901", "R00000000005"}:
            result.update(type="ronghui_tms", tracking_number=params["tracking_number"],
                route_rows=[{"scan_time": "2026-09-09 10:00:00", "site_name": "隔离网点", "status": "已到达"}],
                arrival_progress={"expected_quantity": 2, "arrived_quantity": 2},
                waybill_stub={"recipient_name": "隔离收件人", "recipient_phone": "00000000001",
                              "recipient_address": "示例地址", "disp_site": "示例站", "settlement_weight": "0kg",
                              "package_type": "纸箱"})
            if params["tracking_number"] == "R00000000005":
                result["waybill_stub"]["recipient_phone"] = "000****0005"
        return result
    try:
        with patch.object(dispatch, "resolve_account_params", side_effect=lambda params, **kwargs: {**params, "account_id": "isolated-provider"}), \
             patch.object(dispatch, "_load_callable", return_value=provider), \
             patch.object(query_tool, "HTTP_SERVICE_URL", f"http://127.0.0.1:{port}/tms"), \
             patch.object(tms_tool, "HTTP_SERVICE_URL", f"http://127.0.0.1:{port}/tms"):
            yield registry, f"http://127.0.0.1:{port}", calls
    finally:
        routes.bind_direct_business_service(None)
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()


def test_chat_fixed_read_preserves_scope_through_actual_http_and_formatter_data(business_http):
    registry, _, calls = business_http
    actor = Actor(ActorType.CONSOLE_ADMIN, "isolated-admin", ("super_admin",), authenticated_by="mysql_admin_session")
    result = asyncio.run(invoke_registered_reader(catalog=registry, name="query_waybill",
        arguments={"waybill_no": "isolated-001", "query_type": "status"},
        handler=lambda params: query_tool.query_status([params["waybill_no"]]), actor=actor, source="console"))
    assert result["success"] is True, result
    assert result["data"] == {"query_type": "status", "records": [{"waybill_no": "isolated-001", "status": "fixture-status"}], "count": 1}
    assert calls == [{"bill_codes": ["isolated-001"], "account_id": "isolated-provider"}]
    assert "run_id" not in result


def test_console_actual_http_returns_single_business_envelope(business_http):
    _, base_url, calls = business_http
    console = AgentApiServiceMixin()
    console.settings = SimpleNamespace(agent_base_url=base_url, agent_timeout_seconds=5, agent_internal_api_token="isolated-fixture-key")
    result = console._agent_request("POST", "/internal/v1/business/tracking_query", payload={
        "request_id": str(uuid4()), "params": {"tracking_number": "isolated-002"}, "timeout_sec": 5})
    assert result["ok"] is True, result
    assert result["data"] == {"type": "waybill", "waybill_no": "isolated-002"}
    assert calls == [{"tracking_number": "isolated-002", "account_id": "isolated-provider"}]


def test_busy_direct_target_does_not_queue_or_execute_after_rejection():
    async def run():
        semaphore = asyncio.Semaphore(1)
        await semaphore.acquire()
        with patch.dict(dispatch._SEMAPHORES, {"tracking_query": semaphore}), \
             patch.object(dispatch, "_load_callable") as loader:
            status, response = await dispatch.execute_target("tracking_query", dispatch.TaskRequest(params={}), wait_for_stop=True)
            assert status == 409 and response["error_code"] == "BUSINESS_RESOURCE_BUSY"
            semaphore.release()
            await asyncio.sleep(0)
            loader.assert_not_called()
    asyncio.run(run())


def test_release_hold_rejects_console_read_before_provider_io(business_http):
    _, base_url, calls = business_http
    lifecycle = routes._direct_business_service.invocation_service
    lifecycle._hold = lambda: True
    console = AgentApiServiceMixin()
    console.settings = SimpleNamespace(agent_base_url=base_url, agent_timeout_seconds=5, agent_internal_api_token="isolated-fixture-key")
    result = console._agent_request("POST", "/internal/v1/business/tracking_query", payload={
        "request_id": str(uuid4()), "params": {"tracking_number": "isolated-002"}, "timeout_sec": 5})
    assert result["ok"] is False and result["error_code"] == "PLUGIN_RELEASE_HELD"
    assert calls == [] and lifecycle.active_read_count() == 0


def test_cancelled_reader_remains_counted_until_actual_blocking_io_stops():
    async def exercise():
        lifecycle = DirectPluginInvocationService(object(), SimpleNamespace(), None, release_hold_provider=lambda: False)
        entered, finish = threading.Event(), threading.Event()
        def provider():
            entered.set()
            assert finish.wait(timeout=3)
            return {"rows": []}
        task = asyncio.create_task(lifecycle.call_read(operation="isolated-query",
            handler=lambda: call_blocking(provider, timeout_sec=1)))
        assert await asyncio.to_thread(entered.wait, 1)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done() and lifecycle.active_read_count() == 1
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert lifecycle.active_read_count() == 0
    asyncio.run(exercise())


def test_harness_factory_tracking_reaches_actual_http_capability_and_normalizer(business_http):
    from harness_composition import build_read_only_harness_gateway
    _, _, calls = business_http
    async def exercise():
        lifecycle = DirectPluginInvocationService(object(), SimpleNamespace(), None, release_hold_provider=lambda: False)
        runtime = SimpleNamespace(memory=SimpleNamespace(search_knowledge=lambda **kwargs: [], connection_factory=lambda: None))
        gateway = build_read_only_harness_gateway(runtime, invocations=lifecycle)
        # Only the optional database enrichment boundary is empty. The actual
        # tracking tool, capability, HTTP client, route, dispatcher and formatter run.
        with patch.object(track_waybill_tool, "get_waybill_tracking_cache", return_value=None):
            result = await asyncio.to_thread(gateway.handlers()["tracking.lookup"], {"tracking_number": "R12345678901"})
        assert result["可用"] is True and result["找到"] is True, result
        assert result["轨迹"][0]["网点"] == "隔离网点"
        assert lifecycle.active_read_count() == 0
    asyncio.run(exercise())
    assert len(calls) == 1 and calls[0]["account_id"] == "isolated-provider"


def test_ronghui_tracking_uses_live_detail_through_scoped_http(business_http):
    from agent.direct_tool_router import format_track_waybill_reply
    from agent.execution_boundary import execution_capability_scope

    _, _, calls = business_http
    code = "R00000000005"
    with (
        execution_capability_scope("track_waybill", ttl_seconds=60),
        patch.object(track_waybill_tool, "get_waybill_tracking_cache", return_value={"recipient_phone": "00000000009"}),
    ):
        result = track_waybill_tool.run_track_waybill({"tracking_number": code})
    reply = format_track_waybill_reply({"success": True, "data": result})
    assert "收货人：示例收件人 00000000005" in reply and "00000000009" not in reply
    assert "目的站点：示例新站" in reply and "结算重量：12.5 公斤" in reply
    assert "包装类型：托盘" in reply and "纸箱" not in reply
    assert len(calls) == 2 and calls[1]["bill_codes"] == [code]
    assert all(call["account_id"] == "isolated-provider" for call in calls)


def test_default_resolved_account_is_busy_until_actual_read_finishes():
    from agent.orchestration.models import OrchestrationError
    async def exercise():
        lifecycle = DirectPluginInvocationService(object(), SimpleNamespace(), None, release_hold_provider=lambda: False)
        entered, finish = threading.Event(), threading.Event()
        def provider(params):
            assert params["account_id"] == "resolved-default"
            entered.set()
            assert finish.wait(3)
            return {"rows": []}
        with patch.object(dispatch, "resolve_account_params", return_value={"tracking_number": "R12345678901", "account_id": "resolved-default"}), \
             patch.object(dispatch, "_load_callable", return_value=provider):
            task = asyncio.create_task(dispatch.execute_target("tracking_query", dispatch.TaskRequest(params={"tracking_number": "R12345678901"}), read_lifecycle=lifecycle))
            assert await asyncio.to_thread(entered.wait, 1)
            try:
                with pytest.raises(OrchestrationError, match="正在执行"):
                    lifecycle.begin_credentials_change("resolved-default")
                assert lifecycle.active_read_count() == 1
            finally:
                finish.set()
            status, _ = await task
            assert status == 200 and lifecycle.active_read_count() == 0
            lifecycle.begin_credentials_change("resolved-default")()
    asyncio.run(exercise())


def test_receipts_query_registers_each_resolved_provider_account():
    from agent.orchestration.models import OrchestrationError
    from agent.tms_runtime import receipts_query
    async def exercise():
        lifecycle = DirectPluginInvocationService(object(), SimpleNamespace(), None, release_hold_provider=lambda: False)
        entered, finish = threading.Event(), threading.Event()
        def source(params, **kwargs):
            assert params["account_id"] == "receipt-account"
            entered.set()
            assert finish.wait(3)
            return "ronghui", "send", [], {"total": 0, "fetched": 0}, []
        with patch.object(receipts_query, "resolve_account_params", return_value={"account_id": "receipt-account"}), \
             patch.object(receipts_query.receipts_sync, "_fetch_source", side_effect=source):
            task = asyncio.create_task(receipts_query.query_receipts_async({"platform": "ronghui",
                "date_from": "2026-09-09", "date_to": "2026-09-09"}, 5, read_lifecycle=lifecycle))
            assert await asyncio.to_thread(entered.wait, 1)
            try:
                with pytest.raises(OrchestrationError, match="正在执行"):
                    lifecycle.begin_credentials_change("receipt-account")
            finally:
                finish.set()
            assert (await task)["complete"] is True
            assert lifecycle.active_read_count() == 0
    asyncio.run(exercise())

def test_signed_mcp_console_to_agent_http_and_error_contracts(business_http):
    _, base_url, calls = business_http
    console = AgentApiServiceMixin()
    console.settings = SimpleNamespace(agent_base_url=base_url, agent_timeout_seconds=5,
                                       agent_internal_api_token=str(uuid4()))
    principal = {"actor_type": "console_admin", "actor_id": "isolated-admin", "roles": ["super_admin"],
                 "authenticated_by": "mysql_admin_session"}
    ctx = {"_console_principal": principal}
    read = call_business(console, "tracking_query", {"tracking_number": "isolated-009"},
                         trusted_context=ctx, timeout_sec=5)
    assert read["ok"] and read["data"] == {"type": "waybill", "waybill_no": "isolated-009"}, read
    assert calls == [{"tracking_number": "isolated-009", "account_id": "isolated-provider"}]
    executed = []

    async def verified_write(params, actor, request_id, timeout_sec):
        executed.append((params, actor["actor_id"], request_id, timeout_sec, active_tools()))
        return {"ok": False, "error": {"code": "WRITE_OUTCOME_UNKNOWN", "message": "待核验"},
                "data": {"verification": "pending"}}

    routes._direct_business_service.register_call("fixture-verification", verified_write)
    refused = call_business(console, "fixture-verification", {}, trusted_context=ctx, write=True)
    assert refused["error_code"] == "BROWSER_REQUEST_UUID_REQUIRED" and not executed
    request_id = str(uuid4())
    uncertain = call_business(console, "fixture-verification", {"part": 1}, trusted_context=ctx,
                              write=True, request_id=request_id, timeout_sec=20)
    assert not uncertain["ok"] and uncertain["error_code"] == "WRITE_OUTCOME_UNKNOWN"
    assert uncertain["data"] == {"verification": "pending"}
    assert executed == [({"part": 1}, "isolated-admin", request_id, 20, ("business.fixture-verification",))]
    assert active_tools() == ()


def test_unknown_mcp_or_unsigned_identity_never_dispatches(business_http):
    import httpx
    from shared.mcp_business import business_request

    _, base_url, calls = business_http
    wire = business_request("tracking_query", {"tracking_number": "isolated-007"}, str(uuid4()), 10)
    with httpx.Client(base_url=base_url, trust_env=False, timeout=5) as client:
        assert client.post(BUSINESS_PREFIX + "tracking_query", json=wire).status_code == 403
        assert client.post("/mcp/business/tracking_query", json=wire).status_code == 404
        confused = client.post(BUSINESS_PREFIX + "receipts-audit", json=wire)
        assert confused.status_code == 422
    assert not calls


def test_order_settings_and_comparison_only_through_signed_human_mcp(business_http):
    """Exercise the real MCP envelope, identity reload and closed input schema."""
    import base64
    from io import BytesIO

    import httpx
    from PIL import Image

    from agent.waybill_order.access import Access, OrderTools
    from agent.waybill_order.ocr import Engine, OrderOCR, Result
    from agent.waybill_order.workflow import Workflow
    from shared.identity_permissions import IdentityAccess
    from shared.mcp_business import business_request

    _, base_url, calls = business_http
    console = AgentApiServiceMixin()
    console.settings = SimpleNamespace(agent_base_url=base_url, agent_timeout_seconds=5,
                                       agent_internal_api_token=str(uuid4()))
    principal = {"actor_type": "console_admin", "actor_id": "8", "roles": ["super_admin"],
                 "authenticated_by": "mysql_admin_session"}
    identity = IdentityAccess(person_id="fixture-8", active=True, super_admin=True)
    holder = SimpleNamespace(for_actor=lambda actor: identity)
    access = Access(holder, None)
    images = []
    output = BytesIO()
    Image.new("RGB", (64, 48), "white").save(output, "PNG")

    class OCR(OrderOCR):
        def recognize(self, engine, image):
            assert active_tools() == ("business.waybill-order",)
            images.append((engine, image))
            return Result({"goods_name_lines": "合成样品"}, self.model(engine), "")

    engine = OCR(engines={key: Engine("fixture-" + key, "http://127.0.0.1:1/v1") for key in ("paddle", "qwen")})
    store = SimpleNamespace(engine=lambda: "qwen")
    tools = OrderTools(access, Workflow(store, None, {}, access.authorize, engine))
    tools.register(routes._direct_business_service)

    def post(params):
        return call_business(console, "waybill-order", params, trusted_context={"_console_principal": principal},
                             request_id=str(uuid4()), timeout_sec=10, write=True)

    assert post({"action": "settings"})["data"]["engine"] == "qwen"
    assert not post({"action": "start", "fields": {"freight_fee": "10"}})["ok"]
    sample = {"action": "compare", "image": base64.b64encode(output.getvalue()).decode(),
              "fields": {"goods_name_lines": "合成样品"}, "approved_sample": True, "group": "printed",
              "split": "evaluation"}
    assert not post({**sample, "approved_sample": False})["ok"]
    assert not images
    pair = post(sample)
    assert pair["ok"] and "合成样品" not in str(pair) and sample["image"] not in str(pair)
    report = post({"action": "report", "records": [pair["data"]]})
    assert report["ok"] and len(report["data"]["results"]) == 2
    assert all(row["usable"] == 1 for row in report["data"]["results"])
    assert images == [(name, output.getvalue()) for name in ("qwen", "paddle")]

    identity = IdentityAccess(person_id="fixture-8", active=True,
                              console={"waybill.write": "operate", "plugins.execute": "operate"})
    assert post(sample)["error_code"] == "ORDER_ACTION_BLOCKED"
    pasted = {"action": "parse_text", "text": "演练甲 13800000000 虚构市样本区演练路8号"}
    parsed = post(pasted)
    assert parsed["ok"] and parsed["data"]["fields"]["receiver_name"] == "演练甲"
    assert not post({**pasted, "confirm": True})["ok"]
    rejected = post({**pasted, "text": pasted["text"] + " 代收货款"})
    assert rejected["error_code"] == "ORDER_ACTION_BLOCKED" and "演练甲" not in str(rejected)
    assert not post({"action": "prefill", "id": str(uuid4()), "version": 1, "offer": "a", "platform": "yunda"})["ok"]
    assert not post({"action": "switch", "engine": "paddle"})["ok"]
    assert len(images) == 2
    identity = IdentityAccess(person_id="fixture-8", active=False, super_admin=True)
    assert not post(pasted)["ok"]
    assert not post({"action": "settings"})["ok"]
    with httpx.Client(base_url=base_url, trust_env=False, timeout=5) as client:
        wire = business_request("waybill-order", {"action": "settings"}, str(uuid4()), 5)
        assert client.post(BUSINESS_PREFIX + "waybill-order", json=wire).status_code == 403
        assert client.post("/internal/v1/business/waybill-order", json=wire).status_code == 404
    assert not calls
