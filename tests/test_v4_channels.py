"""Isolated V4 ingress. Fake DB sessions and the real pinned SDK's in-memory frame decoder."""
import asyncio
from contextlib import AsyncExitStack, nullcontext
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent import channel_reader, channel_inbox
from agent.release_activity import Admission
import channel_composition
from feishu import bot, gateway, gateway_reader, release_delivery
from feishu.gateway_inbox import GatewayUnavailable, Inbox
import release_channels


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    monkeypatch.setenv("BOYI_FEISHU_GATEWAY", "1")
    monkeypatch.setenv("FEISHU_EVENT_MODE", "websocket")
    for key in ("_ws_thread", "_lease_conn", "_lease_lock_fd"):
        monkeypatch.setattr(bot, key, None)
    monkeypatch.setattr(bot, "_running", False)
    store = Inbox(tmp_path / "channel", "test application", "test material only")
    store.initialize()
    store.heartbeat(12)
    monkeypatch.setattr(Inbox, "configured", classmethod(lambda cls: store))
    guard = Admission()
    for module in (channel_reader, release_channels, release_delivery):
        monkeypatch.setattr(module, "admission", guard)
    return store


def connection(*rows):
    cursor = Mock()
    cursor.fetchone.side_effect = list(rows)
    return SimpleNamespace(cursor=lambda *a: nullcontext(cursor), rollback=Mock(), close=Mock())


def application(inbox):
    return gateway_reader.Reader(inbox, lambda: connection({"gateway_owner": 12}), Mock(), Mock())


def message(event_id="one"):
    return dict(event_id=event_id, msg_type="text", sender_id="sample", chat_type="p2p",
                raw_content='{"text":"isolated-test-body"}', chat_id="example-chat", message_id="m")


def test_sdk_success_ack_follows_durable_ingress_and_error_is_not_acked(inbox):
    import lark_oapi as lark
    import lark_oapi.ws.client as ws
    inbox.heartbeat(12)  # the SDK cold import can exceed the heartbeat TTL

    # Exercise the actual P2 dispatcher and WebSocket response serialization.
    # No network, no lark.Client.start(), no application data.
    receiver = gateway.Receiver(inbox, connection(*([(12, 12)] * 6 + [(12, 13)])))
    handler = gateway.event_handler(lark, receiver)
    cls = gateway.client_type(ws, receiver)
    client = cls.__new__(cls)
    client._event_handler = handler
    client._conn_id = ""
    replies = []

    async def capture(data):
        frame = ws.Frame()
        frame.ParseFromString(data)
        replies.append((json.loads(frame.payload)["code"], inbox.snapshot().waiting))

    client._write_message = capture

    card_value = {"order_action": "quote", "id": "sample-order", "version": 3}
    form = {"weight_kg": "20", "volume_m3": "0.5", "receiver_address": "示例市测试路"}

    async def receive(event_id, *, menu=False, card=False):
        frame = ws._new_ping_frame(1)
        frame.method = ws.FrameType.DATA.value
        frame.headers[0].value = ws.MessageType.EVENT.value
        for key, value in ((ws.HEADER_MESSAGE_ID, "1"), (ws.HEADER_TRACE_ID, "1"),
                           (ws.HEADER_SUM, "1"), (ws.HEADER_SEQ, "0")):
            header = frame.headers.add()
            header.key, header.value = key, value
        kind = "application.bot.menu_v6" if menu else "im.message.receive_v1"
        fields = message(event_id)
        event = {"sender": {"sender_id": {"open_id": "sample"}},
                 "message": {"message_type": "text", "message_id": "m", "chat_type": "p2p",
                             "chat_id": "example-chat", "content": fields["raw_content"]}}
        if menu:
            event = {"event_key": "example", "operator": {"operator_id": {"open_id": "sample"}}}
        if card:
            kind = "card.action.trigger"
            event = {"host": "im_message", "operator": {"open_id": "ou_sample"},
                     "context": {"open_chat_id": "oc_sample", "open_message_id": "om_sample"},
                     "action": {"tag": "button", "value": card_value, "form_value": form}}
        frame.payload = json.dumps({"schema": "2.0", "header": {"event_id": event_id, "event_type": kind},
                                    "event": event}).encode()
        await client._handle_message(frame.SerializeToString())

    async def run():
        await receive("one")
        await receive("one")  # repeat after a lost ACK
        await receive("two", menu=True)
        await receive("card", card=True)
        await receive("card", card=True)  # lost response must not create another job
        await receive("")
        await receive("three")  # receiver no longer owns the lock

    asyncio.run(run())
    assert replies == [(200, 1), (200, 1), (200, 2), (200, 3), (200, 3), (500, 3), (500, 3)]
    assert inbox.snapshot().unfinished == 1
    assert inbox.claim()[1:] == ("message", message())
    assert inbox.claim()[1:] == ("menu", dict(event_id="two", event_key="example", receive_id="sample",
                                            receive_id_type="open_id"))
    assert inbox.claim()[1:] == ("order_card", dict(event_id="card", sender_id="ou_sample", chat_id="oc_sample",
                                                  message_id="om_sample", value=card_value, form=form))
    assert "示例市测试路".encode() not in inbox.path.read_bytes()


def test_store_is_private_and_delivery_unrepeatable_after_owner_crash(inbox):
    inbox.receive("message", message())
    assert inbox.path.stat().st_mode & 0o777 == 0o600
    assert b"isolated-test-body" not in inbox.path.read_bytes()
    assert b"example-chat" not in inbox.path.read_bytes()
    key, kind, fields = inbox.claim()
    assert kind == "message" and fields == message()
    inbox.initialize()  # gateway restarted with an outstanding Agent claim
    inbox.heartbeat(13)
    assert inbox.snapshot().unfinished == 1
    inbox.receive(kind, fields)
    assert inbox.claim() is None
    with pytest.raises(GatewayUnavailable):
        inbox.receive(kind, {**fields, "chat_id": "other"})
    inbox.settle(key, confirmed=False)
    assert inbox.snapshot().unfinished == 1
    with pytest.raises(GatewayUnavailable):
        inbox.settle(key, confirmed=True)
    with pytest.raises(GatewayUnavailable):
        Inbox(inbox.directory, "other", "other").initialize()


def test_safe_release_requires_live_lease_and_current_private_state(inbox, monkeypatch):
    def check(owner):
        with connection({"gateway_owner": owner}).cursor() as cursor:
            return {k: v for k, v in gateway_reader.blockers(cursor).items() if v}
    bad = {"feishu_gateway_unverified": 1}
    assert check(12) == {}
    assert check(11) == bad
    with monkeypatch.context() as patch:
        patch.setattr(channel_inbox, "_birth", lambda pid: "reused")
        assert check(12) == bad
    with monkeypatch.context() as patch:
        patch.setattr(channel_inbox, "time", SimpleNamespace(monotonic=lambda: 1e12))
        assert check(12) == bad
    with monkeypatch.context() as patch:
        patch.setattr(bot, "_running", True)
        assert check(12) == bad
    inbox.receive("message", message())
    assert check(12) == {"feishu_inbox_waiting": 1}
    key, _, _ = inbox.claim()
    assert check(12) == {"feishu_inbox_unverified": 1}
    inbox.settle(key, confirmed=True)
    assert check(12) == {}
    inbox.heartbeat(None)
    assert check(12) == bad
    inbox.heartbeat(12)
    inbox.path.chmod(0o644)
    assert check(12) == bad
    inbox.path.unlink()
    assert check(12) == bad
    assert not inbox.path.exists()


def test_standby_and_frozen_agent_do_not_consume(inbox, monkeypatch):
    inbox.receive("message", message())
    deliver = AsyncMock()
    monkeypatch.setattr(gateway_reader, "dispatch", deliver)

    async def run():
        app = application(inbox)
        async with AsyncExitStack() as stack:
            reader = await channel_composition.prepare_gateway(stack, app.runtime, app.pool, app.lease)
            assert reader.task is None and inbox.snapshot().waiting == 1
            assert channel_reader.admission.freeze() == {}
            assert not await reader.deliver_one()
            assert inbox.snapshot().waiting == 1
            channel_reader.admission.thaw()
            app.lease.check.side_effect = RuntimeError("lost")
            with pytest.raises(RuntimeError, match="lost"):
                await reader.deliver_one()
            assert inbox.snapshot().waiting == 1
            app.lease.check.side_effect = None
            assert await reader.deliver_one()
            inbox.receive("message", message())
            assert not await reader.deliver_one()
            deliver.assert_awaited_once_with("message", message())
            assert not inbox.snapshot().unfinished
    asyncio.run(run())


@pytest.mark.parametrize("error", ("handler", "send"))
def test_unconfirmed_delivery_sticks_and_freeze_waits(inbox, monkeypatch, error):
    async def handle(kind, fields):
        assert channel_reader.admission.freeze() == {"feishu_gateway_event": 1}
        if error == "handler":
            raise OSError()
        assert not release_delivery.send_tracked(lambda: False)

    monkeypatch.setattr(gateway_reader, "dispatch", handle)
    app = application(inbox)
    inbox.receive("message", message())
    if error == "handler":
        with pytest.raises(OSError):
            asyncio.run(app.deliver_one())
    else:
        asyncio.run(app.deliver_one())
    assert inbox.snapshot().unfinished == 1 and inbox.claim() is None


def test_reject_conflicting_modes_and_second_receiver(inbox, monkeypatch):
    assert not bot.websocket_enabled() and not bot.websocket_delivery_unverified()
    with pytest.raises(GatewayUnavailable):
        gateway._acquire(connection((0,)))
    with pytest.raises(GatewayUnavailable):
        gateway._acquire(connection((1,), (11, 12)))
    assert gateway._acquire(connection((1,), (12, 12))) == 12
    monkeypatch.setenv("FEISHU_EVENT_MODE", "webhook")
    with pytest.raises(RuntimeError):
        bot.gateway_enabled()


def test_db_snapshot_includes_gateway_even_during_prewarm(inbox):
    rows = dict.fromkeys(release_channels._CHANNEL_QUERIES, 0)
    inbox.receive("message", message())

    def select(owner):
        conn = connection(rows, {"gateway_owner": owner})
        return release_channels._stored_blockers(lambda: nullcontext(conn))

    assert select(12)["feishu_inbox_waiting"] == 1
    assert select(None)["feishu_gateway_unverified"] == 1


def test_decode_failure_before_typed_callback_is_not_idle(inbox):
    import lark_oapi as lark
    inbox.heartbeat(12)
    receiver = gateway.Receiver(inbox, connection())
    with pytest.raises(GatewayUnavailable):
        gateway.event_handler(lark, receiver).do_without_validation(b"unreadable")
    assert inbox.snapshot().unfinished == 1 and inbox.snapshot().waiting == 0


def test_gateway_never_recreates_deleted_or_truncated_receipts(inbox):
    import sqlite3
    inbox.receive("message", message())
    inbox.path.write_bytes(b"")
    with pytest.raises(sqlite3.DatabaseError):
        inbox.initialize()
    inbox.path.unlink()
    with pytest.raises(OSError):
        inbox.initialize()
    assert not inbox.path.exists()


def test_failed_delivery_does_not_report_a_healthy_reader(inbox):
    async def run():
        app = application(inbox)
        inbox.record_failure()
        probed = asyncio.Event()
        app.runtime.set_feishu_connected.side_effect = lambda value: probed.set()
        app.start()
        await asyncio.wait_for(probed.wait(), 2)
        app.runtime.set_feishu_connected.assert_called_with(False)
        await app.stop()

    asyncio.run(run())


@pytest.mark.parametrize("fault", ["unparseable", "missing_header", "utf8", "fragment", "complete"])
def test_pinned_sdk_blocks_broken_frames_and_unassembled_events_across_restarts(inbox, fault):
    import lark_oapi as lark
    import lark_oapi.ws.client as ws

    inbox.heartbeat(12)
    receiver = gateway.Receiver(inbox, connection((12, 12)))
    cls = gateway.client_type(ws, receiver)
    client = cls.__new__(cls)
    client._event_handler = gateway.event_handler(lark, receiver)
    client._conn_id = ""
    client._write_message = AsyncMock()
    cache = {}
    client._cache = SimpleNamespace(get=cache.get, set=lambda key, value, timeout: cache.update({key: value}))

    def frame(payload, seq):
        f = ws._new_ping_frame(1)
        f.method = ws.FrameType.DATA.value
        f.headers[0].value = ws.MessageType.EVENT.value
        count = "2" if fault in ("fragment", "complete") else "1"
        if fault != "missing_header":
            for key, value in ((ws.HEADER_MESSAGE_ID, "1"), (ws.HEADER_TRACE_ID, "1"),
                               (ws.HEADER_SUM, count), (ws.HEADER_SEQ, str(seq))):
                header = f.headers.add()
                header.key, header.value = key, value
        f.payload = payload
        return f.SerializeToString()

    async def run():
        payload = json.dumps({
            "schema": "2.0", "header": {"event_id": "one", "event_type": "application.bot.menu_v6"},
            "event": {"event_key": "example", "operator": {"operator_id": {"open_id": "sample"}}},
        }).encode()
        first = b"\xff" if fault == "utf8" else payload[:10]
        await client._handle_message(b"\xff" if fault == "unparseable" else frame(first, 0))
        client._write_message.assert_not_awaited()
        assert inbox.snapshot().unfinished == 1 and inbox.snapshot().waiting == 0
        if fault == "complete":
            await client._handle_message(frame(payload[10:], 1))
            client._write_message.assert_awaited_once()
            assert inbox.snapshot().unfinished == 0 and inbox.snapshot().waiting == 1
        inbox.initialize()
        inbox.heartbeat(12)
        assert inbox.snapshot().unfinished == int(fault != "complete")

    asyncio.run(run())


def test_concurrent_gateway_deliveries_keep_their_own_ack_and_worker_result(inbox, monkeypatch):
    started, finish = threading.Event(), threading.Event()
    failed = inbox.receive("message", message("failed"))
    good = inbox.receive("message", message("good"))

    def fail():
        started.set()
        assert finish.wait(3)
        return False

    async def handle(kind, fields):
        send = fail if fields["event_id"] == "failed" else lambda: True
        await asyncio.to_thread(release_delivery.send_tracked, send)

    monkeypatch.setattr(gateway_reader, "dispatch", handle)

    async def run():
        first = asyncio.create_task(application(inbox).deliver_one())
        try:
            assert await asyncio.to_thread(started.wait, 2)
            assert await application(inbox).deliver_one()
            assert inbox.phase(good) == "done" and inbox.phase(failed) == "claimed"
            assert channel_reader.admission.counts() == {"feishu_gateway_event": 1, "feishu_send": 1}
        finally:
            finish.set()
        assert await first
        assert inbox.phase(failed) == "unknown" and inbox.snapshot().unfinished == 1
        assert channel_reader.admission.counts() == {}
        assert inbox.claim() is None

    asyncio.run(run())
