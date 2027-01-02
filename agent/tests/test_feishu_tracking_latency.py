"""Feishu direct tracking overlaps only its progress send, never its final reply."""

import asyncio
import logging
import threading
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import channel_composition
from agent.release_activity import delivery_scope
from feishu import bot, message_handler as handler, text_delivery

NUMBER = "82900000001"
START = "tool_start:track_waybill"
RESULT = "tool_reply:track_waybill"


def _setup(monkeypatch, lookup):
    monkeypatch.setattr(bot, "get_agent_core", lambda: SimpleNamespace(execute_tool=lookup))
    monkeypatch.setattr(handler, "get_pending", lambda *_: None)
    monkeypatch.setattr(handler, "_FEISHU_BINDING_RUNTIME", None)


async def _message():
    await handler._handle_im_message_data(msg_type="text", chat_type="p2p", chat_id="fake-chat",
                                          sender_id="fake-user", raw_content={"text": NUMBER},
                                          event_id="fake-event")


@pytest.mark.parametrize("case", ["success", "read_error", "send_error", "cancel"])
def test_progress_and_read_overlap_and_both_drain(monkeypatch, case):
    async def run():
        progress, read = asyncio.Event(), asyncio.Event()
        finish_progress, finish_read = asyncio.Event(), asyncio.Event()
        events = []

        async def reply(_chat, _text, receive_id_type="chat_id", *, reply_type="text"):
            if reply_type == START:
                assert handler._COMMAND_CONTEXT.get().event_id == "fake-event"
                events.append("progress")
                progress.set()
                await finish_progress.wait()
                events.append("sent")
                if case == "send_error":
                    raise TimeoutError("send failed")
            else:
                events.append(reply_type)

        async def lookup(tool, params, **kwargs):
            assert kwargs["execution_context"]["feishu_event_id"] == "fake-event"
            assert kwargs["actor"].actor_id == "fake-user" and kwargs["source"] == "feishu"
            assert tool == "track_waybill" and params["tracking_number"] == NUMBER
            events.append("read")
            read.set()
            await finish_read.wait()
            events.append("returned")
            if case == "read_error":
                raise RuntimeError("read failed")
            return {"success": True, "data": {"tracking_number": NUMBER, "type": "best", "route_rows": []}}

        _setup(monkeypatch, lookup)
        monkeypatch.setattr(handler, "_reply_text", reply)
        task = asyncio.create_task(_message())
        try:
            await asyncio.wait_for(asyncio.gather(progress.wait(), read.wait()), 2)
            assert events == ["progress", "read"]
            if case == "cancel":
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
            if case == "send_error":
                finish_progress.set()
            else:
                finish_read.set()
            await asyncio.sleep(0)
            assert not task.done() and len(events) == 3
        finally:
            finish_progress.set()
            finish_read.set()
        if case in {"send_error", "cancel"}:
            with pytest.raises(TimeoutError if case == "send_error" else asyncio.CancelledError):
                await task
            assert sorted(events[2:]) == ["returned", "sent"]
        else:
            await task
            assert events[2:] == ["returned", "sent", RESULT if case == "success" else "text"]

    asyncio.run(run())


def test_other_channel_retains_sequential_delivery(monkeypatch):
    events = []

    async def reply(_chat, _text):
        events.append("send")
        await asyncio.sleep(0)
        events.append("sent")

    async def lookup(*_, **kwargs):
        events.append("lookup")
        return {"success": True, "data": {"type": "best", "tracking_number": NUMBER, "route_rows": []}}

    _setup(monkeypatch, lookup)
    monkeypatch.setattr(handler, "_CHANNEL_REPLY_SENDERS", {"wechat:": reply})
    asyncio.run(handler.handle_channel_text(actor_id="wechat:test", event_id="test", text=NUMBER))
    assert events == ["send", "sent", "lookup", "send", "sent"]


def test_sdk_timeout_is_per_tracking_send_no_retry_or_private_timing(monkeypatch, caplog):
    # Exercise the pinned SDK with authentication and transport replaced before use.
    from lark_oapi.api.im.v1.resource import message
    from lark_oapi.core.http import transport

    calls = []

    def request(*args, timeout, **kwargs):
        calls.append(timeout)
        if len(calls) == 3:
            raise TimeoutError
        return SimpleNamespace(status_code=200, headers={}, content=b'{"code":0}')

    monkeypatch.setattr(text_delivery, "os", SimpleNamespace(getenv=lambda *_: "test"))
    monkeypatch.setattr(message, "verify", lambda *_: None)
    monkeypatch.setattr(transport.requests, "request", request)
    caplog.set_level(logging.INFO, logger="feishu")

    async def run():
        with delivery_scope() as delivery:
            for kind in (START, RESULT):
                await handler._reply_text("fake-chat", NUMBER, reply_type=kind)
            assert delivery.confirmed()
        with delivery_scope() as delivery:
            with pytest.raises(TimeoutError):
                await handler._reply_text("fake-chat", NUMBER, reply_type=START)
            assert not delivery.confirmed()
        await handler._reply_text("fake-chat", "other tool", reply_type="text")

    asyncio.run(run())
    assert calls == [10.0, 10.0, 10.0, None]
    timings = [r.getMessage() for r in caplog.records if r.getMessage().startswith("feishu tracking |")]
    assert len(timings) == 3 and "confirmed=False" in timings[-1]
    assert all("queue_ms=" in t and "sdk_ms=" in t and "send_ms=" in t
               and "fake-chat" not in t and NUMBER not in t for t in timings)


def test_gateway_sdk_warmup_is_managed_and_does_not_delay_startup(monkeypatch):
    async def run():
        loop = asyncio.get_running_loop()
        loading, finish, done = asyncio.Event(), threading.Event(), threading.Event()

        def warm():
            loop.call_soon_threadsafe(loading.set)
            finish.wait(3)
            done.set()

        reader = SimpleNamespace(check=Mock(), stop=AsyncMock())
        monkeypatch.setattr(channel_composition, "Reader", lambda *_: reader)
        monkeypatch.setattr(channel_composition.Inbox, "configured", lambda: object())
        monkeypatch.setattr(text_delivery, "load_reply_sdk", warm)
        async with AsyncExitStack() as stack:
            monkeypatch.setattr(channel_composition, "gateway_enabled", lambda: False)
            assert await channel_composition.prepare_gateway(stack, None, None, None) is None
            assert not loading.is_set()
            monkeypatch.setattr(channel_composition, "gateway_enabled", lambda: True)
            try:
                assert await channel_composition.prepare_gateway(stack, None, None, None) is reader
                await asyncio.wait_for(loading.wait(), 2)
                assert not done.is_set()
            finally:
                finish.set()
        assert done.is_set()
        reader.stop.assert_awaited_once()

    asyncio.run(run())
