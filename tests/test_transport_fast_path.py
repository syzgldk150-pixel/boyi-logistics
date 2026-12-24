"""Transport routing, isolation and timing with no live models, credentials or external readers."""
import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from agent.agent_actions.business_actions import BusinessActions
from agent.chat_text_queries import ChatTextQueries
from agent.core import AgentCore
from agent.harness.errors import HarnessError
from agent.harness.sessions import InMemoryHarnessSessionRepository
from agent.harness_application import HarnessConversationService
from agent.harness_online import OnlineHarnessSidecar
from agent.orchestration.models import Actor, ActorType
from agent.transport_intents import parse_transport_intent
from scripts.replay_transport_shortcuts import examples, replay
from tests.chat_runtime_support import configure_chat
from tests.test_identity_interfaces import MutableAuthority

ACTOR = Actor(ActorType.CONSOLE_ADMIN, "17", ("admin",), authenticated_by="mysql_admin_session", channel="agent")
BILL = "R97000000002"
QUESTION = f"帮我查最近七天融辉派件回单 {BILL}"


def test_offline_replay_matches_exact_parameters_and_never_selects_unexpected_tools():
    assert len({example.text for example in examples()}) == 1000
    report = replay()
    assert report["failed_indices"] == []
    assert report["correct_reads"] == report["auto_reads"] == 340
    assert report["unexpected_tools"] == 0


def _result(**overrides):
    row = {"waybill_no": BILL, "receipt_no": "REC-991", "direction": "receive", "platform": "ronghui",
           "photo_count": 0, "receipt_status": "已签回", "audit_status": "待审核", "note": "内部信息不应出现在回复中"}
    return {"ok": True, "data": {"complete": True, "rows": [row],
                                 "pagination": {"page": 1, "page_size": 20, "total": 1}, **overrides}}


def _service(invoke, *, permission=True, handbook=None, reader=None):
    authority = MutableAuthority("ai.chat", "business.query") if permission else MutableAuthority("ai.chat")
    business = BusinessActions(invoke=invoke, cs_accounts=lambda: [], identity_access=authority, today=lambda: date(2026, 10, 8))
    recorder = Mock()
    router = ChatTextQueries(reader or Mock(side_effect=AssertionError("unexpected reader")),
                             business_actions=business, handbook_provider=handbook)
    service = HarnessConversationService(
        repository=InMemoryHarnessSessionRepository(), identity_access=authority, text_queries=router,
        sidecar_factory=Mock(side_effect=AssertionError("no model, catalogue or session fallback")), turn_recorder=recorder)
    session = service.create_session(actor=ACTOR, request_id=str(uuid4()))
    return service, recorder, dict(actor=ACTOR, request_id=str(uuid4()), session_id=session.session_id, message=QUESTION)


def test_receipts_exact_and_replay_and_audit_clock(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr("agent.harness_application.time", SimpleNamespace(monotonic=lambda: clock[0]))

    def reply(*_):
        clock[0] += 1.375
        return _result()

    invoke = Mock(side_effect=reply)
    service, recorder, args = _service(invoke)
    result = service.send_message(**args)
    text = result.assistant_message.content
    assert "已签回" in text and "待审核" in text and "照片 0 张" in text and "内部信息" not in text
    assert service.send_message(**args).replayed and invoke.call_count == 1
    name, params, principal, _ = invoke.call_args.args
    assert principal["actor_id"] == ACTOR.actor_id and name == "receipts-query"
    assert params == dict(platform="ronghui", direction="receive", exact_waybill_no=BILL, date_from="2026-10-02",
                          date_to="2026-10-08", page=1, page_size=20)
    recorder.submit.assert_called_once()
    turn = recorder.submit.call_args.args[0]
    assert turn.duration_ms == 1375 and turn.outcome == "FIXED" and turn.model is None
    assert turn.decisions[0].action_id == "receipts.query" and turn.decisions[0].decision == "EXECUTE"


@pytest.mark.parametrize("broken", [
    _result(complete=False), _result(rows=[]), _result(rows=[{"waybill_no": "unrelated"}]),
    {"ok": False, "error_code": "AUTH_REQUIRED", "error": "内部信息"},
])
def test_failed_receipt_cannot_be_counted_as_empty_or_retry(broken):
    invoke = Mock(return_value=broken)
    service, recorder, args = _service(invoke)
    text = service.send_message(**args).assistant_message.content
    assert "失败" in text and "无数据" not in text and "内部信息" not in text
    assert invoke.call_count == 1
    turn = recorder.submit.call_args.args[0]
    assert turn.outcome == "FIXED" and turn.error_code == "RECEIPT_QUERY_FAILED"


@pytest.mark.parametrize("forbidden", ["identity", "handbook"])
def test_handbook_and_actor_checked_for_fixed_receipt(forbidden):
    invoke = Mock()
    handbook = Mock(enforced=Mock(return_value="本次测试禁止查询")) if forbidden == "handbook" else None
    service, recorder, args = _service(invoke, permission=forbidden != "identity", handbook=lambda: handbook)
    assert "没有执行" in service.send_message(**args).assistant_message.content
    assert recorder.submit.call_args.args[0].decisions[0].decision == "REJECT"
    invoke.assert_not_called()


def test_raising_direct_read_is_recorded_and_never_delegated():
    service, recorder, args = _service(Mock(), reader=Mock(side_effect=RuntimeError("untrusted error")))
    args["message"] = "查物流 987600001"
    with pytest.raises(HarnessError) as error:
        service.send_message(**args)
    assert error.value.code == "FIXED_QUERY_FAILED" and "untrusted" not in str(error.value)
    assert recorder.submit.call_args.args[0].error_code == "FIXED_QUERY_FAILED"


@pytest.mark.parametrize("text", [
    "帮我支付这笔运费", "替我给司机转账", "确认开单", "直接按系统价出单", "这个价格可以就开单",
    "把运费改为 8 元", "帮我判断能否开单", "开单最后一步帮我点确认", "查完后付款",
    "帮我改代收款", "把这票改价后正式开单", "给我打款", "确认系统报价", "批准运费",
])
def test_human_only_request_does_not_start_catalog_or_model(text):
    service, recorder, args = _service(Mock())
    args["message"] = text
    assert "本人" in service.send_message(**args).assistant_message.content
    assert recorder.submit.call_args.args[0].tool_calls == 0


@pytest.mark.parametrize("text", ["付款方式有哪些", "昨天的回单", "查询付款记录", "预填开单草稿", "帮我开单草稿", "查询开单日期"])
def test_ordinary_questions_not_captured_as_actions(text):
    assert parse_transport_intent(text) is None


@pytest.mark.parametrize("actor_id, channel", [("wechat:offline", "wechat"), ("sample-id", "feishu")])
def test_channel_exact_lookup_is_measured_once_without_recording_raw_event(actor_id, channel):
    actor = Actor(ActorType.FEISHU_USER, actor_id, ("admin",), authenticated_by="feishu_admin_binding")
    data = {"tracking_number": BILL, "route_rows": []}
    core = AgentCore(direct_tool_runners={"track_waybill": Mock(return_value=data)})
    recorder = Mock()
    configure_chat(core, turn_recorder=recorder)
    read = dict(actor=actor, source="feishu", execution_context={"feishu_event_id": "synthetic-event"})
    assert asyncio.run(core.execute_tool("track_waybill", {"tracking_number": BILL}, **read))["success"]
    turn = recorder.submit.call_args.args[0]
    assert turn.outcome == "FIXED" and turn.channel == channel
    assert BILL not in turn.message_text and "synthetic-event" not in turn.message_text
    asyncio.run(core.handle_message(BILL, actor=actor, source="feishu", conversation_id="sample", request_id="second"))
    assert recorder.submit.call_count == 2


def test_model_error_keeps_the_name_only_if_a_call_was_started(monkeypatch):
    model = AsyncMock(side_effect=RuntimeError("model unavailable"))
    recorder = Mock()
    core = AgentCore()
    core.llm = SimpleNamespace(chat=model)
    service, _ = configure_chat(core, turn_recorder=recorder)
    original = OnlineHarnessSidecar.run

    def run(sidecar, **kwargs):
        sidecar._llm.public_status = lambda: {"configured": True, "model": "test-model"}
        return original(sidecar, **kwargs)

    monkeypatch.setattr(OnlineHarnessSidecar, "run", run)
    with pytest.raises(HarnessError):
        asyncio.run(core.handle_message("概括一下今天的业务情况", actor=ACTOR, source="console"))
    turn = recorder.submit.call_args.args[0]
    assert turn.outcome == "ERROR" and turn.model == "test-model"
    model.assert_awaited_once()


@pytest.mark.parametrize("actor_id", ["wechat:test", "ou-isolated"])
@pytest.mark.parametrize("message", ["帮我查韵达 987600001 到哪了", "请帮我付款", QUESTION])
def test_channels_keep_transport_away_from_dynamic_plugin_dispatch(monkeypatch, actor_id, message):
    from feishu import bot, message_handler as messages

    actor = Actor(ActorType.FEISHU_USER, actor_id, ("admin",), authenticated_by="feishu_admin_binding")
    binding = SimpleNamespace(handle_binding_text=Mock(return_value=None), resolve_actor=Mock(return_value=actor))
    core = SimpleNamespace(handle_message=AsyncMock(return_value={"reply": "已处理"}))
    dynamic = AsyncMock(side_effect=AssertionError("reserved transport intent reached a plugin"))
    monkeypatch.setattr(bot, "get_agent_core", lambda: core)
    monkeypatch.setattr(messages, "_FEISHU_BINDING_RUNTIME", binding)
    monkeypatch.setattr(messages, "_dispatch_service_v2_feishu_command", dynamic)
    monkeypatch.setattr(messages, "get_pending", lambda _: None)
    monkeypatch.setattr(messages, "_reply_text", AsyncMock())
    context = messages.FeishuCommandContext(event_id="e-test", actor_id=actor_id, chat_id=actor_id)
    token = messages._COMMAND_CONTEXT.set(context)
    try:
        asyncio.run(messages._process_and_reply(message, actor_id, actor_id))
    finally:
        messages._COMMAND_CONTEXT.reset(token)
    dynamic.assert_not_awaited()
    core.handle_message.assert_awaited_once_with(message=message, user_id=actor_id, actor=actor,
                                                conversation_id=actor_id, source="feishu", request_id="e-test")


def test_real_composition_calls_only_bounded_tracking_reader_and_the_registered_business_service():
    from harness_composition import build_chat_text_queries

    async def exercise():
        reader = AsyncMock(return_value={"success": True, "data": {
            "tracking_number": "987600001", "type": "yunda", "summary": {"route_count": 0}, "route_rows": [],
        }})
        receipts = Mock(return_value=_result())
        business = BusinessActions(invoke=receipts, cs_accounts=lambda: [])
        router = build_chat_text_queries(SimpleNamespace(execute_tool=reader), business_actions=business)
        service = HarnessConversationService(repository=InMemoryHarnessSessionRepository(), text_queries=router)
        session = service.create_session(actor=ACTOR, request_id=str(uuid4()))
        for text, word in (("韵达 987600001 签收了吗", "暂无扫描"), (QUESTION, "已签回")):
            receipt = await asyncio.to_thread(service.send_message, actor=ACTOR, session_id=session.session_id,
                                              request_id=str(uuid4()), message=text)
            assert word in receipt.assistant_message.content
        reader.assert_awaited_once()
        assert reader.await_args.kwargs["timeout_seconds"] == 15 and reader.await_args.kwargs["source"] == "console"
        assert receipts.call_count == 1

    asyncio.run(exercise())
