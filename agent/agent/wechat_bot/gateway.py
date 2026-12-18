"""Optional persistent iLink poller and the corresponding Agent-side sender.

The original poll loop still authenticates the sender, claims the receipt, and
owns the cursor. It cannot advance a batch before the Agent confirms delivery.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import logging
import os

from agent.channel_inbox import GatewayUnavailable, Inbox
from agent.channel_reader import ChannelReader
from agent.wechat_bot.channel import (
    LEASE_NAME, WeChatChannelRuntime, WeChatConsumerLease, _delivery_failure,
)
from agent.wechat_bot.ilink import ILinkClient
from agent.wechat_bot.receipts import ReceiptJournal, UnconfirmedDelivery
from agent.wechat_bot.tokens import DEFAULT_ROOT, WeChatTokenStore
from shared.async_work import drain_thread
from shared.wechat_bot import MESSAGE_TYPE_USER, wechat_actor_id
from shared.wechat_bot_repository import WeChatDeviceRepository


def enabled():
    flag = os.getenv("BOYI_WECHAT_GATEWAY", "0").strip()
    if flag not in ("0", "1"):
        raise GatewayUnavailable("Invalid WeChat gateway configuration")
    return flag == "1"


def configured():
    identity = json.dumps([os.getenv("AGENT_DB_HOST", "127.0.0.1"),
                           os.getenv("AGENT_DB_PORT", "3306"), os.getenv("AGENT_DB_NAME", "agent_db")])
    return Inbox(DEFAULT_ROOT.resolve() / "gateway", identity, os.getenv("AGENT_INTERNAL_API_TOKEN", ""),
                 channel="wechat", kinds=("device",))


def observe(cursor, inbox):
    return inbox.observe_owner(cursor, LEASE_NAME)


def blockers(cursor):
    if not enabled():
        return {}
    try:
        inbox = configured()
        state = observe(cursor, inbox)
        # Includes a claim in the window before the poller stages a payload.
        receipts = ReceiptJournal(inbox.directory.parent).outstanding()
    except Exception:
        return {"wechat_gateway_unverified": 1}
    return {"wechat_inbox_waiting": state.waiting, "wechat_inbox_unverified": state.unfinished,
            "wechat_gateway_receipts": receipts}


class PinnedLease(WeChatConsumerLease):
    """A fresh process must reconcile device state before a new lease can poll."""
    def acquire(self):
        if getattr(self, "_attempted", False):
            raise GatewayUnavailable("WeChat gateway cannot reacquire a lost session")
        self._attempted = True
        return super().acquire()


class Receiver(WeChatChannelRuntime):
    """The private receiver never calls a business handler or sends a reply."""

    _persistent_poll = True

    def __init__(self, *, inbox, **kwargs):
        super().__init__(deliver=None, **kwargs)
        self.inbox = inbox
        self.owner = None

    async def _poll(self, row):
        try:
            return await super()._poll(row)
        finally:
            if row["device_id"] in self._uncertain:
                # Do not lose a rejected batch or cursor failure on restart.
                await drain_thread(self.inbox.record_failure)

    async def _save_cursor(self, row, new_buf):
        current = await drain_thread(self._devices.get_active, row["device_id"])
        if not current or any(current[k] != row[k] for k in ("device_id", "ilink_bot_id", "owner_user_id")):
            raise UnconfirmedDelivery("WeChat device changed before cursor commit")
        await super()._save_cursor(row, new_buf)

    async def _dispatch(self, row, message):
        # Called *after* _accept has authenticated the device's owner and
        # committed the existing ReceiptJournal claim. Never stage bot tokens.
        fields = dict(device=row["device_id"], bot=row["ilink_bot_id"], owner=self.owner,
                      event_id=f'{wechat_actor_id(row["device_id"])}:{str(message["message_id"]).strip()}',
                      message={k: message[k] for k in _MESSAGE_FIELDS if k in message})
        key = await drain_thread(self.inbox.receive, "device", fields)
        while True:
            phase = await drain_thread(self.inbox.phase, key)
            if phase == "done":
                return
            if phase not in ("waiting", "claimed"):
                raise UnconfirmedDelivery("Agent did not confirm WeChat delivery")
            await asyncio.sleep(0.1)

    async def stop(self):
        # A lost session may already have another receiver. Never send a
        # disconnect on its behalf. Device revocation retains its own path.
        self._released = True
        await super().stop()

    async def run(self):
        if not await drain_thread(self._lease.acquire):
            raise GatewayUnavailable("WeChat receiver already active")
        self.owner = await drain_thread(self._lease.owner)
        await drain_thread(self.inbox.initialize)
        tick = 0
        while True:
            if tick % 5 == 0:
                await self.reconcile()
            async with self._lease_lock:
                if await drain_thread(self._lease.owner) != self.owner:
                    raise GatewayUnavailable("WeChat consumer changed")
            busy = bool(await self.release_blockers()) or any(
                task.done() or self._states.get(device) != "online" for device, task in self._pollers.items())
            await drain_thread(self.inbox.heartbeat, self.owner, busy=busy)
            await asyncio.sleep(1)
            tick += 1


_MESSAGE_FIELDS = ("message_type", "from_user_id", "message_id", "context_token", "item_list")


class Sender(WeChatChannelRuntime):
    """An Agent owns the chat handler, login API and replies, never the long poll."""

    def __init__(self, *, inbox, pool, agent_lease, **kwargs):
        super().__init__(lease=None, **kwargs)
        if agent_lease is None:
            raise GatewayUnavailable("Missing Agent execution lease")
        self.reader = ChannelReader(inbox, pool, agent_lease, name="wechat", observe=observe,
                                    deliver=self._deliver_event, connected=lambda _: None)

    async def _reply_credentials(self, device_id):
        row = await drain_thread(self._devices.get_active, device_id)
        credentials = self._tokens.load(device_id)
        context = self._contexts.get(device_id)
        if (not row or row["device_id"] != device_id or not credentials
                or any(credentials[k] != row[k] for k in ("ilink_bot_id", "owner_user_id"))
                or (context and context[0] != row["owner_user_id"])):
            raise UnconfirmedDelivery("WeChat reply target changed")
        return credentials

    async def _deliver_event(self, kind, fields):
        row = await drain_thread(self._devices.get_active, fields["device"])
        message = fields["message"]
        credentials = self._tokens.load(fields["device"])
        current = await drain_thread(self.reader.check)
        if (kind != "device" or current.owner != fields["owner"] or not row
                or not credentials or any(credentials[k] != row[k] for k in ("ilink_bot_id", "owner_user_id"))
                or row["ilink_bot_id"] != fields["bot"] or row["device_id"] != fields["device"]
                or message.get("message_type") != MESSAGE_TYPE_USER
                or row["owner_user_id"] != message.get("from_user_id")
                or fields["event_id"] != f'{wechat_actor_id(row["device_id"])}:{str(message["message_id"]).strip()}'):
            raise UnconfirmedDelivery("WeChat source identity changed")
        failed = asyncio.Event()
        token = _delivery_failure.set(failed)
        try:
            await self._dispatch(row, message)
            if failed.is_set():
                raise UnconfirmedDelivery("WeChat reply not confirmed")
        finally:
            _delivery_failure.reset(token)

    def start(self):
        self.reader.start()

    async def stop(self):
        await self.reader.stop()
        self._stopping = self._closing = True

    async def reconcile(self):
        # The independent poller picks up binding changes from MySQL.
        return None

    async def prepare_for_activation(self):
        return await self.release_ready()

    async def release_ready(self):
        if self._closing or self._stopping or (self.reader.task and self.reader.task.done()):
            return False
        try:
            await drain_thread(self.reader.check)
            return True
        except Exception:
            return False

    async def freeze_for_handover(self):
        if blockers := await self.release_blockers():
            return blockers
        self.reader.paused = self._closing = True
        return await self.release_blockers()

    async def resume_after_handover(self):
        self.reader.paused = self._closing = False
        if not await self.release_ready():
            raise GatewayUnavailable("WeChat receiver ownership unavailable")


def _connect():
    import pymysql
    from shared.mysql_connection import mysql_tls_options

    return pymysql.connect(
        host=os.getenv("AGENT_DB_HOST", "127.0.0.1"), port=int(os.getenv("AGENT_DB_PORT", "3306")),
        user=os.getenv("AGENT_DB_USER", "agent"), password=os.getenv("AGENT_DB_PASS", ""),
        database=os.getenv("AGENT_DB_NAME", "agent_db"), charset="utf8mb4", autocommit=False,
        cursorclass=pymysql.cursors.DictCursor, connect_timeout=5, read_timeout=5, write_timeout=5,
        **mysql_tls_options(os.getenv("AGENT_DB_SSL_CA")),
    )


async def serve():
    from agent.runtime_config import load_agent_environment

    if os.getenv("BOYI_GATEWAY_SERVICE") != "wechat" or os.getenv("BOYI_RELEASE_SLOT") or not enabled():
        raise GatewayUnavailable("Invalid standalone WeChat role")
    load_agent_environment()
    os.umask(0o077)
    logging.disable(logging.ERROR)
    inbox = configured()
    inbox.directory.parent.mkdir(mode=0o700, exist_ok=True)
    client = ILinkClient()
    channel = Receiver(inbox=inbox, devices=WeChatDeviceRepository(_connect), tokens=WeChatTokenStore(),
                       client=client, lease=PinnedLease(_connect))
    try:
        await channel.run()
    finally:
        if channel.owner:
            with suppress(Exception):
                await drain_thread(inbox.heartbeat, None)
        await channel.stop()
        await client.close()


if __name__ == "__main__":
    try:
        asyncio.run(serve())
    except Exception:
        raise SystemExit("WeChat gateway stopped without confirmed ownership or delivery") from None
