"""Memory-only iLink client and isolated receipt/state files. No live device."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent import channel_reader
from agent.channel_inbox import GatewayUnavailable, Inbox
from agent.release_activity import Admission
from agent.wechat_bot import gateway
from agent.wechat_bot.channel import WeChatConsumerLease
from agent.wechat_bot.ilink import ILinkError, PollTimeout
from agent.wechat_bot.receipts import ReceiptJournal, UnconfirmedDelivery

DEVICE = "00000000-0000-0000-0000-000000000001"
ROW = {"device_id": DEVICE, "ilink_bot_id": "bot", "owner_user_id": "owner"}


class MemoryDevice:
    def __init__(self, root):
        self.receipts = ReceiptJournal(root)
        self.cursor = ""

    def load(self, device):
        assert device == DEVICE
        return {"token": "offline", "base_url": "https://test.invalid", **ROW}

    def load_cursor(self, device):
        return self.cursor

    def save_cursor(self, device, buf):
        self.cursor = buf


def connection(row):
    cursor = Mock()
    cursor.fetchone.return_value = row
    return SimpleNamespace(cursor=lambda *args: nullcontext(cursor), close=Mock(), rollback=Mock())


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("BOYI_WECHAT_GATEWAY", "1")
    monkeypatch.setattr(channel_reader, "admission", Admission())
    store = Inbox(tmp_path / "channel", "test application", "offline", channel="wechat", kinds=("device",))
    store.initialize()
    store.heartbeat(4)
    monkeypatch.setattr(gateway, "configured", lambda: store)
    devices = SimpleNamespace(get_active=Mock(return_value=ROW), record_connection=Mock())
    tokens = MemoryDevice(tmp_path / "devices")
    client = SimpleNamespace(notify=AsyncMock(), send_text=AsyncMock(), download_image=AsyncMock(return_value=b"pic"))
    args = dict(inbox=store, devices=devices, tokens=tokens, client=client)
    lease = Mock()
    lease.alive.return_value = True
    receiver = gateway.Receiver(lease=lease, **args)
    receiver.owner = 4
    owner = {"gateway_owner": 4}
    sender = gateway.Sender(agent_lease=Mock(), pool=lambda: connection(owner), deliver=AsyncMock(),
                            deliver_image=AsyncMock(), **args)
    return SimpleNamespace(gateway=receiver, sender=sender, tokens=tokens, client=client, devices=devices,
                           inbox=store, owner=owner)


async def poll_one(setup, *, images=False, implicit=False):
    async def get(*args, **kwargs):
        setup.gateway._stopping = True
        item = ({"type": 2, "image_item": {"unused": True}} if images
                else {"type": 1, "text_item": {"text": "isolated inbound"}})
        message = dict(message_id="stable", from_user_id="owner", message_type=1, item_list=[item])
        batch = {"get_updates_buf": "cursor-2", "msgs": [message, message]}
        return batch if implicit else dict(batch, ret=0)

    setup.client.get_updates = get
    await setup.gateway._poll(ROW)


async def receive(setup, **kwargs):
    task = asyncio.create_task(poll_one(setup, **kwargs))
    for _ in range(150):
        if setup.inbox.snapshot().waiting == 1:
            break
        await asyncio.sleep(.01)
    else:
        pytest.fail("No durable ingress")
    assert setup.tokens.receipts.outstanding() == 1
    assert setup.tokens.cursor == ""
    return task


@pytest.mark.parametrize("images", [False, True])
@pytest.mark.parametrize("implicit", [False, True])
def test_persistent_poll_waits_for_activated_agent_and_deduplicates_batch(setup, images, implicit):
    async def run():
        assert await setup.sender.prepare_for_activation()
        assert setup.sender.reader.task is None
        # Freeze the old slot before an event arrives. The same long poll and
        # MySQL owner remain in place while the new slot prepares.
        assert await setup.sender.freeze_for_handover() == {}
        task = await receive(setup, images=images, implicit=implicit)
        assert not await setup.sender.reader.deliver_one()
        assert (await setup.gateway.release_blockers())["wechat_batches"] == 1
        assert (await setup.sender.release_blockers())["wechat_receipts"] == 1
        with connection(setup.owner).cursor() as cur:
            assert gateway.blockers(cur)["wechat_inbox_waiting"] == 1
        assert not task.done()
        await setup.sender.resume_after_handover()
        setup.sender.start()
        await asyncio.wait_for(task, 3)
        await setup.sender.stop()
        setup.gateway._lease.release.assert_not_called()
        assert setup.tokens.cursor == "cursor-2" and not setup.tokens.receipts.outstanding()
        callback = setup.sender._deliver_image if images else setup.sender._deliver
        callback.assert_awaited_once_with(f"wechat:{DEVICE}", b"pic" if images else "isolated inbound",
                                          f"wechat:{DEVICE}:stable")
        assert not setup.inbox.snapshot().unfinished
        assert not setup.sender._pollers and setup.sender._reconcile_task is None

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["send", "handler", "owner", "revoke", "superseded"])
def test_block_unknown_wechat_delivery_never_advances_cursor_or_replays(setup, failure):
    async def run():
        task = await receive(setup)
        if failure == "send":
            setup.client.send_text.side_effect = ILinkError("offline", "offline")

            async def deliver(actor, *args):
                await setup.sender.send(actor, "synthetic")

            setup.sender._deliver = deliver
        elif failure == "handler":
            setup.sender._deliver.side_effect = OSError("offline")
        elif failure == "owner":
            setup.devices.get_active.return_value = {**ROW, "owner_user_id": "reassigned"}
        elif failure == "revoke":
            setup.devices.get_active.return_value = None
        else:
            setup.owner["gateway_owner"] = 5
            setup.inbox.heartbeat(5)
        with pytest.raises((UnconfirmedDelivery, OSError)):
            await setup.sender.reader.deliver_one()
        await asyncio.wait_for(task, 3)
        assert setup.tokens.cursor == "" and setup.tokens.receipts.outstanding() == 1
        assert setup.inbox.snapshot().unfinished and not setup.inbox.claim()
        assert DEVICE in setup.gateway._uncertain
        assert (await setup.sender.freeze_for_handover())["wechat_receipts"] == 1
        if failure in ("owner", "revoke", "superseded"):
            setup.sender._deliver.assert_not_awaited()

    asyncio.run(run())


def test_real_mysql_owner_and_liveness_required_even_on_idle_channel(setup):
    lease = WeChatConsumerLease(Mock())
    lease._connection = connection({"owner": 4, "session_id": 4})
    assert lease.owner() == 4
    lease._connection = connection({"owner": 4, "session_id": 5})
    with pytest.raises(UnconfirmedDelivery):
        lease.owner()
    setup.owner["gateway_owner"] = None
    assert not asyncio.run(setup.sender.release_ready())
    with connection(setup.owner).cursor() as cur:
        assert gateway.blockers(cur) == {"wechat_gateway_unverified": 1}
    setup.owner["gateway_owner"] = 4
    setup.inbox.heartbeat(4, busy=True)
    with connection(setup.owner).cursor() as cur:
        assert gateway.blockers(cur)["wechat_inbox_unverified"] == 1
    setup.inbox.heartbeat(None)
    with pytest.raises(GatewayUnavailable):
        setup.sender.reader.check()


def test_receiver_lost_lease_cannot_reacquire_or_disconnect_successor(setup):
    conn = connection({"acquired": 1})
    factory = Mock(return_value=conn)
    lease = gateway.PinnedLease(factory)
    assert lease.acquire()
    lease._drop()
    with pytest.raises(GatewayUnavailable):
        lease.acquire()
    factory.assert_called_once()
    setup.gateway._pollers[DEVICE] = None
    asyncio.run(setup.gateway.stop())
    setup.client.notify.assert_not_awaited()


def test_standalone_roles_cannot_bootstrap_in_agent_or_implicit_mode(monkeypatch):
    from agent import runtime_config
    from feishu import gateway as feishu_gateway

    loader = Mock()
    monkeypatch.setattr(runtime_config, "load_agent_environment", loader)
    monkeypatch.delenv("BOYI_GATEWAY_SERVICE", raising=False)
    for role in ("feishu", "wechat"):
        with pytest.raises(GatewayUnavailable):
            feishu_gateway.main() if role == "feishu" else asyncio.run(gateway.serve())
    monkeypatch.setenv("BOYI_RELEASE_SLOT", "A")
    for role in ("feishu", "wechat"):
        monkeypatch.setenv("BOYI_GATEWAY_SERVICE", role)
        with pytest.raises(GatewayUnavailable):
            feishu_gateway.main() if role == "feishu" else asyncio.run(gateway.serve())
    loader.assert_not_called()


@pytest.mark.parametrize("change", [None, {"ret": None}, {"ret": False}, {"errcode": None},
                                     {"msgs": None}, {"get_updates_buf": ""}, {"get_updates_buf": 1},
                                     {"get_updates_buf": " "}, "no_messages", "no_cursor"])
def test_implicit_poll_success_requires_a_complete_batch(setup, change):
    async def run():
        batch = {"msgs": [], "get_updates_buf": "next"}
        if change == "no_messages":
            del batch["msgs"]
        elif change == "no_cursor":
            del batch["get_updates_buf"]
        elif change:
            batch.update(change)

        async def poll(*args, **kwargs):
            setup.gateway._stopping = True
            return batch

        setup.client.get_updates = poll
        await setup.gateway._poll(ROW)
        assert setup.tokens.cursor == ("next" if change is None else "")
        assert setup.inbox.snapshot().unfinished == int(change is not None)
        assert setup.inbox.snapshot().waiting == 0
        assert setup.tokens.receipts.outstanding() == 0

    asyncio.run(run())


@pytest.mark.parametrize("fault", ["lease", "device", "timeout", "invalid"])
def test_empty_batch_cannot_hide_poll_failure_or_advance_stale_cursor(setup, fault):
    async def run():
        async def poll(*args, **kwargs):
            setup.gateway._stopping = True
            if fault == "invalid":
                return {}
            if fault == "timeout":
                return PollTimeout(ret=0, msgs=[], get_updates_buf="")
            if fault == "lease":
                setup.gateway._lease.alive.return_value = False
            else:
                setup.devices.get_active.return_value = None
            return {"ret": 0, "msgs": [], "get_updates_buf": "new"}

        setup.client.get_updates = poll
        await setup.gateway._poll(ROW)
        assert not setup.tokens.cursor
        counts = await setup.gateway.release_blockers()
        assert counts["wechat_connectivity" if fault == "timeout" else "wechat_unconfirmed"] == 1

    asyncio.run(run())


@pytest.mark.parametrize("fault", ["lease", "device"])
def test_lost_lease_or_revocation_after_delivery_does_not_commit_cursor(setup, fault):
    async def run():
        task = await receive(setup)

        async def deliver(*args):
            if fault == "lease":
                setup.gateway._lease.alive.return_value = False
            else:
                setup.devices.get_active.return_value = None

        setup.sender._deliver.side_effect = deliver
        assert await setup.sender.reader.deliver_one()
        await asyncio.wait_for(task, 3)
        assert not setup.tokens.cursor and DEVICE in setup.gateway._uncertain
        setup.inbox.initialize()
        setup.inbox.heartbeat(4)
        assert setup.inbox.snapshot().unfinished == 1
        setup.sender._deliver.assert_awaited_once()
        assert not setup.inbox.claim()

    asyncio.run(run())


@pytest.mark.parametrize("fault", ["poll", "deliver", "reply", "image"])
def test_token_must_still_belong_to_device_owner(setup, fault):
    async def run():
        def reassign():
            setup.tokens.load = Mock(return_value={**setup.tokens.load(DEVICE), "owner_user_id": "other"})

        if fault == "poll":
            reassign()
            await poll_one(setup)
            setup.client.notify.assert_not_awaited()
            assert setup.gateway._states[DEVICE] == "session_expired"
            return
        task = await receive(setup)

        async def deliver(actor, *args):
            reassign()
            if fault == "image":
                await setup.sender.send_image(actor, b"synthetic")
            else:
                await setup.sender.send(actor, "synthetic")

        if fault == "deliver":
            reassign()
        else:
            setup.sender._deliver.side_effect = deliver
        with pytest.raises(UnconfirmedDelivery):
            await setup.sender.reader.deliver_one()
        await asyncio.wait_for(task, 3)
        setup.client.send_text.assert_not_awaited()
        assert not setup.tokens.cursor and setup.tokens.receipts.outstanding() == 1

    asyncio.run(run())
