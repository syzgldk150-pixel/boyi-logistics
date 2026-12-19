"""Long-poll every bound WeChat device and route its text into the chat pipeline.

Only one Agent process consumes WeChat messages: the runtime holds the MySQL
named lock ``logistics_agent_wechat_consumer`` on a dedicated connection and
polls nothing without it. Each device accepts messages only from the WeChat
account that scanned its QR code. Text and WeChat's own voice transcription
are delivered as ``wechat:<device_id>`` with the stable event id
``wechat:<device_id>:<message_id>``; the delivered handler re-checks the
device's live identity for every message, so a revoked device or a changed
identity takes effect at once.
"""
from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from functools import wraps
from typing import Any, Awaitable, Callable

from agent.wechat_bot.ilink import LONG_POLL_TIMEOUT_SECONDS, STALE_TOKEN_ERRCODE, ILinkClient, ILinkError, PollTimeout
from agent.wechat_bot.receipts import UnconfirmedDelivery
from agent.wechat_bot.tokens import WeChatTokenStore
from shared.async_work import drain_thread
from shared.wechat_bot import (
    MESSAGE_TYPE_USER,
    first_image_item,
    has_unsupported_media,
    inbound_text,
    keep_line_breaks,
    parse_wechat_actor_id,
    split_text,
    wechat_actor_id,
)
from shared.wechat_bot_repository import WeChatDeviceRepository

logger = logging.getLogger("agent.wechat_bot")

LEASE_NAME = "logistics_agent_wechat_consumer"
RECONCILE_INTERVAL_SECONDS = 30.0
RETRY_DELAY_SECONDS = 2.0
BACKOFF_DELAY_SECONDS = 30.0
MAX_CONSECUTIVE_FAILURES = 3
STALE_PAUSE_SECONDS = 3600.0
ORPHAN_TOKEN_GRACE_SECONDS = 600.0
DRAIN_TIMEOUT_SECONDS = 1.5
UNSUPPORTED_MEDIA_REPLY = "目前只支持文字和语音消息，请用文字描述要办理的事情。"

Deliver = Callable[[str, str, str], Awaitable[None]]  # (actor_id, text, event_id)


_delivery_failure = ContextVar("wechat_delivery_failure", default=None)


def _tracked_send(function):
    @wraps(function)
    async def tracked(self, *args, **kwargs):
        self._sending += 1
        sent = False
        try:
            if self._released or self._closing:
                raise UnconfirmedDelivery("WeChat consumer released")
            result = await function(self, *args, **kwargs)
            sent = result is not False
            return result
        finally:
            self._sending -= 1
            if not sent:
                failed = _delivery_failure.get()
                if failed is not None:
                    failed.set()
    return tracked


def _confirmed_poll(response: dict) -> bool:
    """iLink can omit both success codes, including on an empty long poll."""
    cursor = response.get("get_updates_buf")
    if "ret" not in response:
        # Only the complete batch envelope can establish implicit success.
        return ("errcode" not in response and isinstance(response.get("msgs"), list)
                and isinstance(cursor, str) and bool(cursor.strip()))
    return (type(response["ret"]) is int and response["ret"] == 0
            and ("msgs" in response or bool(cursor))
            and ("get_updates_buf" not in response or isinstance(cursor, str)))


class WeChatConsumerLease:
    """MySQL named lock held on one raw (never pooled) connection."""

    def __init__(self, connect: Callable[[], Any]):
        self._connect = connect
        self._connection = None

    def acquire(self) -> bool:
        if self._connection is not None:
            return True
        try:
            connection = self._connect()
        except Exception:
            logger.warning("WeChat consumer lease: database unavailable")
            return False
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT GET_LOCK(%s, 0) AS acquired", (LEASE_NAME,))
                row = cursor.fetchone()
            acquired = (row.get("acquired") if isinstance(row, dict) else row[0]) == 1
        except Exception:
            acquired = False
        if not acquired:
            connection.close()
            return False
        self._connection = connection
        return True

    def owner(self) -> int:
        if self._connection is None:
            raise UnconfirmedDelivery("Missing WeChat consumer lease")
        with self._connection.cursor() as cursor:
            cursor.execute("SELECT IS_USED_LOCK(%s) AS owner, CONNECTION_ID() AS session_id", (LEASE_NAME,))
            row = cursor.fetchone()
        if (not isinstance(row, dict) or type(row.get("owner")) is not int
                or row["owner"] <= 0 or row["owner"] != row.get("session_id")):
            raise UnconfirmedDelivery("WeChat consumer lease lost")
        return row["owner"]

    def alive(self) -> bool:
        if self._connection is None:
            return False
        try:
            with self._connection.cursor() as cursor:
                cursor.execute("SELECT IS_USED_LOCK(%s)=CONNECTION_ID() AS owned", (LEASE_NAME,))
                row = cursor.fetchone()
            if (row.get("owned") if isinstance(row, dict) else row[0]) == 1:
                return True
            self._drop()
            return False
        except Exception:
            self._drop()
            return False

    def _drop(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def release(self) -> bool:
        if self._connection is None:
            return False
        try:
            with self._connection.cursor() as cursor:
                cursor.execute("SELECT RELEASE_LOCK(%s) AS released", (LEASE_NAME,))
                row = cursor.fetchone()
            return (row.get("released") if isinstance(row, dict) else row[0]) == 1
        except Exception:
            return False
        finally:
            self._drop()


class WeChatChannelRuntime:
    _persistent_poll = False

    def __init__(self, *, devices: WeChatDeviceRepository, tokens: WeChatTokenStore, client: ILinkClient,
                 lease: WeChatConsumerLease, deliver: Deliver,
                 deliver_image: Callable[[str, bytes, str], Awaitable[None]] | None = None):
        self._devices = devices
        self._tokens = tokens
        self._client = client
        self._lease = lease
        self._deliver = deliver
        self._deliver_image = deliver_image  # quote from a screenshot (feishu/screenshot_quote.py)
        self._pollers: dict[str, asyncio.Task] = {}
        self._states: dict[str, str] = {}
        self._contexts: dict[str, tuple[str, str]] = {}  # device_id -> (to_user_id, context_token)
        self._reconcile_lock = asyncio.Lock()
        self._lease_lock = asyncio.Lock()
        self._paused = self._released = self._closing = False
        self._sending = self._batches = 0
        self._uncertain: set[str] = set()
        self._receiving: dict[tuple[str, str], asyncio.Task] = {}
        self._handlers: set[asyncio.Task] = set()
        self._reconcile_task: asyncio.Task | None = None
        self._stopping = False

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        self._stopping = False
        self._reconcile_task = asyncio.create_task(self._reconcile_loop(), name="wechat-bot-reconcile")

    async def stop(self) -> None:
        self._stopping = True
        if self._reconcile_task is not None:
            self._reconcile_task.cancel()
            await asyncio.gather(self._reconcile_task, return_exceptions=True)
        for device_id in list(self._pollers):
            await self._stop_poller(device_id, notify=not self._released)
        for task in list(self._handlers):
            task.cancel()
        await asyncio.gather(*self._handlers, return_exceptions=True)
        async with self._lease_lock:
            await drain_thread(self._lease.release)

    async def _reconcile_loop(self) -> None:
        while not self._stopping:
            try:
                await self.reconcile()
            except Exception:
                logger.exception("WeChat device reconcile failed")
            await asyncio.sleep(RECONCILE_INTERVAL_SECONDS)

    async def reconcile(self) -> None:
        async with self._reconcile_lock:
            if not self._paused and not self._stopping:
                await self._reconcile()

    async def _reconcile(self) -> None:
        async with self._lease_lock:
            held = await drain_thread(self._lease.alive) or await drain_thread(self._lease.acquire)
        if not held:
            for device_id in list(self._pollers):
                await self._stop_poller(device_id, notify=False)
            return
        rows = await asyncio.to_thread(self._devices.active_devices)
        active = {row["device_id"]: row for row in rows}
        for device_id in list(self._pollers):
            if device_id not in active:
                await self.device_revoked(device_id)
        for device_id in self._tokens.device_ids(older_than_seconds=ORPHAN_TOKEN_GRACE_SECONDS):
            if device_id not in active:
                # Revoked elsewhere; the token must not linger. The grace period
                # covers a binding whose token is saved just before its row commits.
                self._tokens.delete(device_id)
        for device_id, row in active.items():
            if device_id in self._uncertain:
                continue
            if device_id not in self._pollers or self._pollers[device_id].done():
                self._pollers[device_id] = asyncio.create_task(self._poll(dict(row)), name=f"wechat-poll-{device_id}")

    async def prepare_for_activation(self) -> bool:
        """Lease-only step on a candidate that already holds the Agent lock."""
        async with self._lease_lock:
            if self._reconcile_task is not None or self._pollers or self._stopping or self._paused:
                return False
            if await drain_thread(self._tokens.receipts.outstanding):
                return False
            return await drain_thread(self._lease.acquire) and await drain_thread(self._lease.alive)

    async def release_ready(self) -> bool:
        async with self._lease_lock:
            # Unconfirmed messages are business blockers, separate from lock
            # ownership. They must not prevent the incumbent from serving again.
            return not (self._paused or self._stopping or self._closing) and await drain_thread(self._lease.alive)

    async def release_blockers(self) -> dict[str, int]:
        receipts = await asyncio.to_thread(self._tokens.receipts.outstanding)
        counts = {
            "wechat_batches": self._batches,
            "wechat_delivery": len(self._handlers),
            "wechat_receipts": receipts,
            "wechat_unconfirmed": len(self._uncertain),
            "wechat_connectivity": sum(state in {"error", "session_expired"} for state in self._states.values()),
            "wechat_sending": self._sending,
            "wechat_reconcile": int(self._reconcile_lock.locked()),
        }
        return {k: v for k, v in counts.items() if v}

    async def freeze_for_handover(self) -> dict[str, int]:
        if self._released:
            return {}
        if blockers := await self.release_blockers():
            return blockers
        # Give every outstanding long poll a chance to end naturally. Cancelling
        # an HTTP receive cannot prove whether iLink has delivered a batch.
        self._paused = True
        if self._pollers:
            done, waiting = await asyncio.wait(list(self._pollers.values()), timeout=DRAIN_TIMEOUT_SECONDS)
            if waiting or any(t.cancelled() or t.exception() or t.result() is False for t in done):
                return {"wechat_poll": len(waiting) or 1}
        if blockers := await self.release_blockers():
            return blockers
        async with self._lease_lock:
            self._closing = True
            if self._sending or not await drain_thread(self._lease.release):
                return {"wechat_lease": 1}
            self._released = True
        self._pollers.clear()
        return {}

    async def resume_after_handover(self) -> None:
        if not self._paused:
            return
        self._paused = self._released = self._closing = False
        await self.reconcile()
        async with self._lease_lock:
            if not await drain_thread(self._lease.alive):
                raise RuntimeError("WeChat consumer ownership unverified")

    async def device_bound(self, device_id: str) -> None:
        await self.reconcile()

    async def device_revoked(self, device_id: str) -> None:
        await self._stop_poller(device_id, notify=True)
        self._contexts.pop(device_id, None)
        self._states.pop(device_id, None)
        self._tokens.delete(device_id)

    async def _stop_poller(self, device_id: str, *, notify: bool) -> None:
        task = self._pollers.pop(device_id, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if notify:
            credentials = self._tokens.load(device_id)
            if credentials:
                await self._client.notify(credentials["base_url"], credentials["token"], start=False)

    async def _set_state(self, device_id: str, state: str, *, message_received: bool = False) -> None:
        if self._states.get(device_id) == state and not message_received:
            return
        self._states[device_id] = state
        try:
            await asyncio.to_thread(self._devices.record_connection, device_id, state, message_received=message_received)
        except Exception:
            logger.warning("WeChat device state not saved device_id=%s", device_id)

    # -- polling ---------------------------------------------------------
    async def _poll(self, row: dict) -> bool | None:
        device_id = row["device_id"]
        credentials = self._tokens.load(device_id)
        if (not credentials or credentials["ilink_bot_id"] != row["ilink_bot_id"]
                or credentials.get("owner_user_id") != row["owner_user_id"]):
            logger.error("WeChat device has no matching bot token device_id=%s", device_id)
            await self._set_state(device_id, "session_expired")
            return False
        base_url, token = credentials["base_url"], credentials["token"]
        await self._set_state(device_id, "connecting")
        await self._client.notify(base_url, token, start=True)
        try:
            buf = self._tokens.load_cursor(device_id)
        except (ValueError, OSError):
            self._uncertain.add(device_id)
            logger.error("WeChat cursor unavailable, delivery paused")
            return False
        timeout = LONG_POLL_TIMEOUT_SECONDS
        failures = 0
        while not self._stopping and not self._paused:
            try:
                response = await self._client.get_updates(base_url, token, buf, timeout=timeout)
            except ILinkError as exc:
                failures += 1
                logger.warning("WeChat getupdates failed device_id=%s code=%s attempt=%d", device_id, exc.code, failures)
                await self._set_state(device_id, "error")
                await asyncio.sleep(BACKOFF_DELAY_SECONDS if failures >= MAX_CONSECUTIVE_FAILURES else RETRY_DELAY_SECONDS)
                failures = 0 if failures >= MAX_CONSECUTIVE_FAILURES else failures
                continue
            if isinstance(response, PollTimeout):
                if self._paused:
                    return False
                if self._persistent_poll:
                    # An HTTP timeout is not an empty upstream batch.
                    await self._set_state(device_id, "error")
                    continue
            suggested = response.get("longpolling_timeout_ms")
            if isinstance(suggested, int) and suggested > 0:
                timeout = min(max(suggested / 1000.0, 5.0), 120.0)
            ret, errcode = response.get("ret"), response.get("errcode")
            if ret not in (None, 0) or errcode not in (None, 0):
                if STALE_TOKEN_ERRCODE in (ret, errcode):
                    logger.error("WeChat bot session expired device_id=%s; pausing 60 minutes", device_id)
                    await self._set_state(device_id, "session_expired")
                    await asyncio.sleep(STALE_PAUSE_SECONDS)
                    continue
                failures += 1
                logger.warning("WeChat getupdates rejected device_id=%s ret=%s errcode=%s", device_id, ret, errcode)
                await self._set_state(device_id, "error")
                await asyncio.sleep(BACKOFF_DELAY_SECONDS if failures >= MAX_CONSECUTIVE_FAILURES else RETRY_DELAY_SECONDS)
                failures = 0 if failures >= MAX_CONSECUTIVE_FAILURES else failures
                continue
            failures = 0
            self._batches += 1
            try:
                if self._persistent_poll and not _confirmed_poll(response):
                    raise UnconfirmedDelivery("Missing WeChat poll confirmation")
                if self._lease is not None and response.get("msgs"):
                    async with self._lease_lock:
                        if not await drain_thread(self._lease.alive):
                            raise UnconfirmedDelivery("WeChat lease lost")
                await self._set_state(device_id, "online")
                messages = response.get("msgs", [])
                if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
                    raise UnconfirmedDelivery("Invalid WeChat batch")
                new_buf = response.get("get_updates_buf")
                if messages and (not isinstance(new_buf, str) or not new_buf):
                    raise UnconfirmedDelivery("WeChat batch missing cursor")
                handlers = []
                for message in messages:
                    task = await self._accept(row, message, strict=True)
                    if task is not None:
                        handlers.append(task)
                if handlers:
                    results = await asyncio.gather(*handlers, return_exceptions=True)
                    if any(isinstance(result, BaseException) for result in results):
                        raise UnconfirmedDelivery("Incomplete WeChat batch")
                if isinstance(new_buf, str) and new_buf and new_buf != buf:
                    await self._save_cursor(row, new_buf)
                    buf = new_buf
            except Exception as exc:
                self._uncertain.add(device_id)
                logger.error("WeChat batch not acknowledged: %s", type(exc).__name__)
                return
            finally:
                self._batches -= 1

    async def _save_cursor(self, row: dict, new_buf: str) -> None:
        # Delivery can outlive a lease, even for an empty long poll.
        async with self._lease_lock:
            if self._lease is None or not await drain_thread(self._lease.alive):
                raise UnconfirmedDelivery("WeChat lease lost before cursor commit")
            await drain_thread(self._tokens.save_cursor, row["device_id"], new_buf)

    async def _accept(self, row: dict, message: dict, *, strict=False) -> asyncio.Task | None:
        device_id = row["device_id"]
        if message.get("message_type") != MESSAGE_TYPE_USER:
            return
        sender = message.get("from_user_id")
        if sender != row["owner_user_id"]:
            logger.warning("WeChat message from a non-owner ignored device_id=%s", device_id)
            return
        message_id = str(message.get("message_id") or "").strip()
        if not message_id or len(message_id) > 64:
            if strict:
                raise UnconfirmedDelivery("WeChat message missing a stable id")
            logger.warning("WeChat message without a stable id ignored device_id=%s", device_id)
            return
        key = (device_id, message_id)
        if key in self._receiving:
            return self._receiving[key]
        receipt = await drain_thread(self._tokens.receipts.claim, device_id, message_id)
        if receipt is None:
            return
        task = asyncio.create_task(self._handle(receipt, row, message), name=f"wechat-message-{device_id}")
        self._handlers.add(task)
        self._receiving[key] = task
        task.add_done_callback(lambda done: self._receiving.pop(key, None))
        task.add_done_callback(self._handler_done)
        return task

    async def _handle(self, receipt: bytes, row: dict, message: dict):
        failed = asyncio.Event()
        _delivery_failure.set(failed)
        await self._dispatch(row, message)
        if failed.is_set():
            raise UnconfirmedDelivery("WeChat reply unconfirmed")
        await drain_thread(self._tokens.receipts.confirm, receipt)

    async def _dispatch(self, row: dict, message: dict):
        device_id, sender = row["device_id"], row["owner_user_id"]
        message_id = str(message["message_id"]).strip()
        context_token = message.get("context_token")
        if isinstance(context_token, str) and context_token:
            self._contexts[device_id] = (sender, context_token)
        await self._set_state(device_id, "online", message_received=True)
        actor_id = wechat_actor_id(device_id)
        text = inbound_text(message)
        logger.info("wechat inbound | device=%s | kind=%s | chars=%d", device_id,
                    "text" if text else "media" if has_unsupported_media(message) else "other", len(text))
        if not text:
            image = first_image_item(message)
            if image is not None and self._deliver_image is not None:
                await self._deliver_picture(actor_id, image, f"{actor_id}:{message_id}")
            elif has_unsupported_media(message):
                await self.send(actor_id, UNSUPPORTED_MEDIA_REPLY)
            return
        await self._deliver(actor_id, text, f"{actor_id}:{message_id}")

    async def _deliver_picture(self, actor_id: str, image_item: dict, event_id: str) -> None:
        try:
            image = await self._client.download_image(image_item)
        except ILinkError as exc:
            logger.warning("WeChat image not downloaded code=%s", exc.code)
            await self.send(actor_id, f"图片没有收到：{exc}。可以直接发“报价 地址，重量”。")
            return
        await self._deliver_image(actor_id, image, event_id)

    def _handler_done(self, task: asyncio.Task) -> None:
        self._handlers.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("WeChat message handling failed: %s", type(task.exception()).__name__)

    # -- replies ---------------------------------------------------------
    async def _reply_credentials(self, device_id: str):
        return self._tokens.load(device_id)

    @_tracked_send
    async def send_image(self, receive_id: str, image: bytes) -> None:
        """Send one picture back to the device's owner; raises ILinkError so the caller can say why."""
        device_id = parse_wechat_actor_id(receive_id)
        credentials = await self._reply_credentials(device_id) if device_id is not None else None
        if not credentials:
            raise ILinkError("ILINK_DEVICE_UNAVAILABLE", "微信设备没有可用的登录令牌")
        context = self._contexts.get(device_id)
        to_user = context[0] if context else credentials["owner_user_id"]
        await self._client.send_image(credentials["base_url"], credentials["token"], to_user_id=to_user,
                                      image=image, context_token=context[1] if context else None)
        logger.info("wechat outbound image | device=%s | bytes=%d", device_id, len(image))

    async def send_admin_notice(self, text: str) -> bool:
        """Only the unique, active, unrestricted super-admin device may receive work orders."""
        if self._stopping or self._closing or not text.strip():
            return False
        self._sending += 1
        try:
            return await self._admin_notice(text)
        finally:
            self._sending -= 1

    async def _admin_notice(self, text: str) -> bool:
        devices = await asyncio.to_thread(self._devices.list_devices)
        targets = [row["device_id"] for row in devices
                   if row["effective"] and row["super_admin"] and row["allowed_permissions"] is None]
        if len(targets) != 1:
            logger.warning("WeChat notice requires exactly one eligible administrator device")
            return False
        device_id = targets[0]
        active = await asyncio.to_thread(self._devices.get_active, device_id)
        if not active:
            return False
        return await self._send_text(device_id, text, expected_owner=active)

    async def send(self, receive_id: str, text: str) -> None:
        device_id = parse_wechat_actor_id(receive_id)
        if device_id is None:
            logger.error("WeChat reply target is not a device")
            return
        await self._send_text(device_id, text)

    @_tracked_send
    async def _send_text(self, device_id: str, text: str, *, expected_owner: dict | None = None) -> bool:
        credentials = await self._reply_credentials(device_id)
        context = self._contexts.get(device_id)
        if not credentials:
            logger.error("WeChat reply dropped: device has no token device_id=%s", device_id)
            return False
        if expected_owner is not None and (
            any(credentials[key] != expected_owner[key] for key in ("ilink_bot_id", "owner_user_id"))
            or (context and context[0] != expected_owner["owner_user_id"])
        ):
            return False
        to_user = context[0] if context else credentials["owner_user_id"]
        context_token = context[1] if context else None
        for chunk in split_text(keep_line_breaks(text)):
            try:
                await self._client.send_text(credentials["base_url"], credentials["token"], to_user_id=to_user,
                                             text=chunk, context_token=context_token)
            except ILinkError as exc:
                logger.error("WeChat reply failed device_id=%s code=%s", device_id, exc.code)
                return False
        logger.info("wechat outbound | device=%s | chars=%d", device_id, len(str(text or "")))
        return True
