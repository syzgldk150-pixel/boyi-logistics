"""Standalone Feishu SDK receiver. No Agent, scheduler or business handlers here."""
from __future__ import annotations

import asyncio
from contextlib import closing, suppress
import logging
import os

from feishu import bot, order_events
from feishu.gateway_inbox import GatewayUnavailable, Inbox


def _fields(event, kind):
    body = event.event
    header = getattr(event, "header", None) or getattr(body, "header", None)
    event_id = str(getattr(header, "event_id", "") or "").strip()
    if kind == "message":
        item = body.message
        fields = dict(event_id=event_id, msg_type=item.message_type, chat_id=item.chat_id,
                      sender_id=body.sender.sender_id.open_id, raw_content=item.content,
                      chat_type=str(getattr(item, "chat_type", "") or ""),
                      message_id=str(getattr(item, "message_id", "") or ""))
        if not all(fields[key] for key in ("msg_type", "chat_id", "sender_id")):
            raise GatewayUnavailable("Incomplete Feishu message")
    elif kind == "order_card":
        fields = order_events.fields(body, event_id)
        if not fields:
            raise GatewayUnavailable("Incomplete Feishu card callback")
    elif kind == "menu":
        operator = body.operator.operator_id
        open_id = str(getattr(operator, "open_id", "") or "").strip()
        fields = dict(event_id=event_id, event_key=str(body.event_key or "").strip(),
                      receive_id=open_id or str(getattr(operator, "user_id", "") or "").strip(),
                      receive_id_type="open_id" if open_id else "user_id")
        if not fields["event_key"] or not fields["receive_id"]:
            raise GatewayUnavailable("Incomplete Feishu menu")
    else:
        raise GatewayUnavailable("Unknown Feishu event")
    return fields


def _owner(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT IS_USED_LOCK(%s),CONNECTION_ID()", (bot._LEASE_NAME,))
        owner, session = cursor.fetchone()
    if type(owner) is not int or owner <= 0 or owner != session:
        raise GatewayUnavailable("Feishu consumer lease lost")
    return owner


def _acquire(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s,0)", (bot._LEASE_NAME,))
        if cursor.fetchone() != (1,):
            raise GatewayUnavailable("Feishu lease unavailable")
    return _owner(connection)


class Receiver:
    """All DB access occurs on the SDK event-loop thread on one non-pooled session."""
    def __init__(self, inbox: Inbox, connection):
        self.inbox = inbox
        self.connection = connection
        self.failed = False
        self.fragments = {}
        self.inflight = 0

    @property
    def busy(self):
        return bool(self.fragments or self.inflight)

    def receive(self, event, kind):
        # lark-oapi 1.5.3 emits the success response only after the handler
        # returns. Raising here routes to the SDK failure response.
        _owner(self.connection)
        self.inbox.receive(kind, _fields(event, kind))

    def unconfirmed(self):
        self.failed = True
        self.inbox.record_failure()
        self.failed = False

    async def monitor(self, client):
        try:
            while True:
                owner = _owner(self.connection)
                if self.failed:
                    self.inbox.record_failure()
                    self.failed = False
                # A running thread alone says nothing about the SDK connection.
                state = getattr(getattr(client, "_conn", None), "state", None)
                self.inbox.heartbeat(owner if getattr(state, "name", None) == "OPEN" else None, busy=self.busy)
                await asyncio.sleep(1)
        except Exception:
            # Unwind Client.start() even if its reconnect loop is still running.
            asyncio.get_running_loop().stop()


def event_handler(lark, receiver):
    dispatcher = (lark.EventDispatcherHandler.builder("", "")
                  .register_p2_im_message_receive_v1(lambda event: receiver.receive(event, "message"))
                  .register_p2_application_bot_menu_v6(lambda event: receiver.receive(event, "menu"))
                  .register_p2_card_action_trigger(lambda event: order_events.sdk(event, receiver=receiver))
                  .build())

    class Handler:
        @staticmethod
        def do_without_validation(payload):
            # A decode / route failure can precede the typed callbacks. Pin the
            # blocker here, before the SDK catches it and responds with 500.
            try:
                return dispatcher.do_without_validation(payload)
            except Exception:
                receiver.unconfirmed()
                raise GatewayUnavailable("Feishu event not acknowledged") from None

    return Handler()


def client_type(ws, receiver):
    """1.5.3 swallows protobuf and UTF-8 errors before reaching the dispatcher."""

    class GatewayClient(ws.Client):
        async def _handle_message(self, msg):
            entered = False
            try:
                frame = ws.Frame()
                frame.ParseFromString(msg)
                if not frame.IsInitialized():
                    raise GatewayUnavailable("Incomplete Feishu frame")
                kind = ws.FrameType(frame.method)
                if kind == ws.FrameType.CONTROL:
                    await self._handle_control_frame(frame)
                    return
                if kind != ws.FrameType.DATA:
                    raise GatewayUnavailable("Unknown Feishu frame")
                receiver.inflight += 1
                entered = True
                receiver.inbox.record_busy(True)
                headers = frame.headers
                if (ws._get_by_key(headers, ws.HEADER_TYPE) != ws.MessageType.EVENT.value
                        or not ws._get_by_key(headers, ws.HEADER_MESSAGE_ID)
                        or int(ws._get_by_key(headers, ws.HEADER_SUM)) < 1):
                    raise GatewayUnavailable("Unsupported Feishu event frame")
                # Keep SDK dispatch, success/error response and ACK ordering.
                await self._handle_data_frame(frame)
            except asyncio.CancelledError:
                receiver.unconfirmed()
                raise
            except Exception:
                # Persist unknown delivery before clearing the in-flight flag.
                receiver.unconfirmed()
            finally:
                if entered:
                    receiver.inflight -= 1
                    if not receiver.failed:
                        receiver.inbox.record_busy(receiver.busy)

        def _combine(self, msg_id, total, seq, payload):
            if (not 0 <= seq < total or total > 4096
                    or receiver.fragments.setdefault(msg_id, total) != total):
                raise GatewayUnavailable("Conflicting Feishu fragments")
            data = super()._combine(msg_id, total, seq, payload)
            if data is not None:
                receiver.fragments.pop(msg_id)
            return data

    return GatewayClient


def serve(inbox, connection):
    import lark_oapi as lark
    import lark_oapi.ws.client as ws
    from importlib.metadata import version

    if version("lark-oapi") != "1.5.3":
        raise GatewayUnavailable("Unverified Feishu SDK version")
    _acquire(connection)
    inbox.initialize()
    receiver = Receiver(inbox, connection)
    client = client_type(ws, receiver)(
        app_id=os.environ["FEISHU_APP_ID"], app_secret=os.environ["FEISHU_APP_SECRET"],
        event_handler=event_handler(lark, receiver), log_level=lark.LogLevel.CRITICAL)
    watch = ws.loop.create_task(receiver.monitor(client))
    try:
        client.start()
        raise GatewayUnavailable("Feishu receiver stopped")
    finally:
        watch.cancel()
        with suppress(Exception):
            inbox.heartbeat(None, busy=receiver.busy or receiver.failed)


def main():
    from agent.runtime_config import load_agent_environment

    if os.getenv("BOYI_GATEWAY_SERVICE") != "feishu" or os.getenv("BOYI_RELEASE_SLOT") or not bot.gateway_enabled():
        raise GatewayUnavailable("Invalid standalone Feishu role")
    load_agent_environment()
    if not bot.gateway_enabled() or os.getenv("FEISHU_WS_LEASE_DISABLED", "").strip().lower() in {"1", "true", "yes"}:
        raise GatewayUnavailable("Feishu gateway requires the consumer lease")
    logging.disable(logging.ERROR)  # SDK errors can include URLs or payloads
    os.umask(0o077)
    inbox = Inbox.configured()
    with closing(bot._db_connect_for_lease()) as connection:
        serve(inbox, connection)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Feishu gateway stopped without confirmed ownership or delivery") from None
