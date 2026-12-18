"""No live device or iLink connection. Test two slots using the same private state."""
from __future__ import annotations

import asyncio
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent.wechat_bot import channel
from agent.wechat_bot.ilink import ILinkError
from agent.wechat_bot.receipts import ReceiptJournal, UnconfirmedDelivery
from agent.wechat_bot.tokens import WeChatTokenStore

DEVICE = str(uuid.UUID(int=1))
ROW = {"device_id": DEVICE, "ilink_bot_id": "bot", "owner_user_id": "owner"}


class Lease:
    def __init__(self, held=True):
        self.held = held

    def acquire(self):
        self.held = True
        return True

    def alive(self):
        return self.held

    def release(self):
        owned = self.held
        self.held = False
        return owned


def runtime(tmp_path, *, deliver=None, lease=None):
    tokens = WeChatTokenStore(tmp_path / "state")
    tokens.save(DEVICE, token="synthetic", base_url="https://example.invalid", ilink_bot_id="bot", owner_user_id="owner")
    devices = SimpleNamespace(active_devices=Mock(return_value=[]), record_connection=Mock())
    client = SimpleNamespace(notify=AsyncMock(), send_text=AsyncMock())
    return channel.WeChatChannelRuntime(devices=devices, tokens=tokens, lease=lease or Lease(),
                                        client=client, deliver=deliver or AsyncMock())


def batch(*ids):
    return {"ret": 0, "get_updates_buf": "next", "msgs": [
        {"message_type": 1, "from_user_id": "owner", "message_id": item,
         "item_list": [{"type": 1, "text_item": {"text": "offline"}}]} for item in ids
    ]}


async def poll_once(consumer, response):
    async def once(*args, **kwargs):
        consumer._stopping = True
        return response

    consumer._client.get_updates = once
    await consumer._poll(ROW)


def test_whole_batch_precedes_cursor_and_second_slot_never_redelivers(tmp_path):
    async def run():
        delivered = []
        started, finish = asyncio.Event(), asyncio.Event()

        async def deliver(_actor, _text, event_id):
            delivered.append(event_id)
            if event_id.endswith(":one"):
                started.set()
                await finish.wait()

        first = runtime(tmp_path, deliver=deliver)
        task = asyncio.create_task(poll_once(first, batch("one", "two", "one")))
        await asyncio.wait_for(started.wait(), timeout=2)
        assert first._tokens.load_cursor(DEVICE) == ""
        blockers = await first.release_blockers()
        assert blockers["wechat_batches"] == 1 and blockers["wechat_receipts"] >= 1
        assert await first.freeze_for_handover()
        assert first._lease.held
        finish.set()
        await task
        assert not await first.release_blockers()
        assert first._tokens.load_cursor(DEVICE) == "next"
        second = runtime(tmp_path, deliver=deliver)
        await poll_once(second, batch("one", "two", "three"))
        assert sorted(event.rsplit(":", 1)[-1] for event in delivered) == ["one", "three", "two"]
        assert second._tokens.receipts.outstanding() == 0
        assert second._tokens.receipts.path.stat().st_mode & 0o777 == 0o600

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["handler", "send", "missing_id"])
def test_uncertain_batch_neither_advances_cursor_nor_replays_effects(tmp_path, failure):
    async def run():
        delivered = []

        async def deliver(actor, _text, event_id):
            delivered.append(event_id)
            if failure == "send":
                await first.send(actor, "reply")
            else:
                raise RuntimeError("interrupted")

        first = runtime(tmp_path, deliver=deliver)
        first._client.send_text.side_effect = ILinkError("OFFLINE", "offline")
        first._tokens.save_cursor(DEVICE, "previous")
        payload = batch("" if failure == "missing_id" else "one")
        await poll_once(first, payload)
        assert first._tokens.load_cursor(DEVICE) == "previous"
        assert (await first.release_blockers())["wechat_unconfirmed"] == 1
        second = runtime(tmp_path, deliver=deliver)
        await poll_once(second, payload)
        assert second._tokens.load_cursor(DEVICE) == "previous"
        assert (await second.release_blockers())["wechat_unconfirmed"] == 1
        if failure != "missing_id":
            assert len(delivered) == 1
            assert second._tokens.receipts.outstanding() == 1
            assert not await runtime(tmp_path, lease=Lease(False)).prepare_for_activation()

    asyncio.run(run())


def test_two_consumers_cannot_claim_same_delivery(tmp_path):
    def claim():
        try:
            return ReceiptJournal(tmp_path).claim(DEVICE, "same")
        except UnconfirmedDelivery:
            return "uncertain"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: claim(), range(2)))
    assert outcomes.count("uncertain") == 1
    digest = next(value for value in outcomes if isinstance(value, bytes))
    journal = ReceiptJournal(tmp_path)
    assert journal.outstanding() == 1
    journal.confirm(digest)
    assert journal.claim(DEVICE, "same") is None
    with pytest.raises(UnconfirmedDelivery):
        journal.confirm(digest)


def test_read_only_uninitialized_receipts_do_not_touch_disk(tmp_path):
    journal = ReceiptJournal(tmp_path / "absent")
    assert journal.outstanding() == 0
    assert not journal.path.parent.exists()
    journal.path.parent.mkdir()
    journal.path.write_bytes(b"broken")
    with pytest.raises(sqlite3.DatabaseError):
        journal.outstanding()


def test_prepared_consumer_has_lease_but_no_polls_or_business_writes(tmp_path):
    async def run():
        candidate = runtime(tmp_path, lease=Lease(False))
        assert await candidate.prepare_for_activation()
        assert await candidate.release_ready()
        candidate._devices.active_devices.assert_not_called()
        candidate._devices.record_connection.assert_not_called()
        candidate._client.notify.assert_not_awaited()
        assert not candidate._pollers
        await candidate.stop()
        assert not candidate._lease.held

    asyncio.run(run())


def test_mysql_connection_liveness_does_not_prove_lock_ownership():
    conn = Mock()
    from contextlib import nullcontext

    cursor = Mock()
    conn.cursor.return_value = nullcontext(cursor)
    cursor.fetchone.side_effect = [(1,), (0,)]
    lease = channel.WeChatConsumerLease(lambda: conn)
    assert lease.acquire()
    assert not lease.alive()
    assert "IS_USED_LOCK" in cursor.execute.call_args.args[0]
    conn.close.assert_called_once()
    assert not lease.release()


def test_poll_timeout_never_cancels_old_receive_or_releases_lease(tmp_path, monkeypatch):
    monkeypatch.setattr(channel, "DRAIN_TIMEOUT_SECONDS", 0.01)

    async def run():
        active = runtime(tmp_path)
        active._devices.active_devices.return_value = [ROW]
        started, finish = asyncio.Event(), asyncio.Event()

        async def receive(*args, **kwargs):
            started.set()
            await finish.wait()
            active._stopping = True
            return batch("one")

        active._client.get_updates = receive
        await active.reconcile()
        await asyncio.wait_for(started.wait(), timeout=2)
        poll = active._pollers[DEVICE]
        assert await active.freeze_for_handover() == {"wechat_poll": 1}
        assert active._lease.held and not poll.done()
        await active.resume_after_handover()
        assert active._pollers[DEVICE] is poll
        finish.set()
        await poll
        assert active._tokens.load_cursor(DEVICE) == "next"
        active._deliver.assert_awaited_once()

    asyncio.run(run())


def test_idle_handover_reversible_and_stale_stop_never_notifies_new_connection(tmp_path):
    async def run():
        active = runtime(tmp_path)
        assert not await active.freeze_for_handover()
        assert not active._lease.held and not await active.release_ready()
        await active.reconcile()
        assert not active._lease.held
        await active.resume_after_handover()
        assert await active.release_ready()
        assert not await active.freeze_for_handover()
        await active.stop()
        active._client.notify.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("issue", ["corrupt_cursor", "missing_cursor"])
def test_missing_delivery_evidence_never_rewinds_or_dispatches(tmp_path, issue):
    async def run():
        consumer = runtime(tmp_path)
        payload = batch("one")
        if issue == "corrupt_cursor":
            (tmp_path / "state" / DEVICE / "cursor.json").write_text("{}")
        else:
            del payload["get_updates_buf"]
        await poll_once(consumer, payload)
        assert (await consumer.release_blockers())["wechat_unconfirmed"] == 1
        consumer._deliver.assert_not_awaited()

    asyncio.run(run())


def test_http_timeout_during_drain_is_not_delivery_evidence(tmp_path):
    async def run():
        active = runtime(tmp_path)
        started = asyncio.Event()

        async def receive(*args, **kwargs):
            started.set()
            while not active._paused:
                await asyncio.sleep(0)
            return channel.PollTimeout(ret=0, msgs=[], get_updates_buf="")

        active._client.get_updates = receive
        active._pollers[DEVICE] = asyncio.create_task(active._poll(ROW))
        await asyncio.wait_for(started.wait(), timeout=2)
        assert await active.freeze_for_handover() == {"wechat_poll": 1}
        assert active._lease.held
        await active.resume_after_handover()
        assert await active.release_ready()

    asyncio.run(run())


def test_finished_standalone_wechat_failure_is_not_an_unconfirmed_batch(tmp_path):
    async def run():
        consumer = runtime(tmp_path)
        started, finish = asyncio.Event(), asyncio.Event()

        async def fail(*args, **kwargs):
            started.set()
            await finish.wait()
            raise ILinkError("OFFLINE", "offline")

        consumer._client.send_text.side_effect = fail
        task = asyncio.create_task(consumer._send_text(DEVICE, "isolated"))
        await asyncio.wait_for(started.wait(), 2)
        assert await consumer.freeze_for_handover() == {"wechat_sending": 1}
        finish.set()
        assert await task is False
        consumer._client.send_text.assert_awaited_once()
        assert not await consumer.freeze_for_handover()

    asyncio.run(run())
