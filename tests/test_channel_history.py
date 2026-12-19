"""Channel fault history against private, local inboxes. No network or live accounts."""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from agent.channel_history import FailureTracker
from scripts.upgrade_channel_history import install
from agent.channel_inbox import GatewayUnavailable, Inbox
from agent.wechat_bot.receipts import ReceiptJournal

OWNER = 37


@pytest.fixture
def clock(monkeypatch):
    value = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(time, "monotonic", lambda: value.now)
    return value


def make_inbox(root, channel="feishu"):
    kind = "message" if channel == "feishu" else "device"
    inbox = Inbox(root / "gateway", "test application", "offline", channel=channel, kinds=(kind,))
    inbox.initialize()
    with inbox._db(write=True) as db:
        install(db)
    inbox.heartbeat(OWNER)
    inbox.record_failure()
    return inbox


def marker(inbox):
    with inbox._db() as db:
        return db.execute("SELECT failed FROM channel").fetchone()[0]


def history(inbox):
    with inbox._db() as db:
        return db.execute("""SELECT legacy, marks, archived_utc IS NOT NULL
                             FROM channel_incidents ORDER BY id""").fetchall()


def blocked(tracker, owner=OWNER):
    try:
        assert tracker.observe(owner) is False
    except GatewayUnavailable:
        pass


def beat(clock, inbox, *, busy=False, owner=OWNER):
    clock.now += 1.1
    inbox.heartbeat(owner, busy=busy)


def recover(clock, inbox, tracker):
    for _ in range(4):
        beat(clock, inbox)
        if tracker.observe(OWNER):
            return
    pytest.fail("Repeated healthy heartbeats did not retire the fault")


@pytest.mark.parametrize("channel", ["feishu", "wechat"])
def test_only_stable_heartbeats_retire_fault_without_replaying_receipts(tmp_path, clock, channel):
    inbox = make_inbox(tmp_path, channel)
    journal = ReceiptJournal(tmp_path)
    if channel == "wechat":
        receipt = journal.claim("test-device", "id")
    fields = {"event_id": "id"}
    key = inbox.receive(inbox.kinds[0], fields)
    assert inbox.claim()[0] == key
    inbox.settle(key, confirmed=True)
    if channel == "wechat":
        journal.confirm(receipt)
    tracker = FailureTracker(inbox)
    assert inbox.snapshot().unfinished == 1
    assert tracker.observe(OWNER) is False
    beat(clock, inbox)
    assert tracker.observe(OWNER) is False
    assert marker(inbox) == 1
    recover(clock, inbox, tracker)
    assert marker(inbox) == inbox.snapshot().unfinished == 0
    assert history(inbox) == [(0, 1, 1)]
    assert tracker.observe(OWNER) is False
    assert inbox.receive(inbox.kinds[0], fields) == key
    assert inbox.phase(key) == "done" and inbox.claim() is None
    if channel == "wechat":
        assert journal.claim("test-device", "id") is None
    inbox.record_failure()
    assert history(inbox) == [(0, 1, 1), (0, 1, 0)]
    assert inbox.snapshot().unfinished == 1
    assert tracker.observe(OWNER) is False
    recover(clock, inbox, tracker)
    assert history(inbox) == [(0, 1, 1), (0, 1, 1)]


def test_another_failure_while_already_failed_invalidates_prior_observations(tmp_path, clock):
    inbox = make_inbox(tmp_path)
    tracker = FailureTracker(inbox)
    assert tracker.observe(OWNER) is False
    beat(clock, inbox)
    assert tracker.observe(OWNER) is False
    # Match the old receiver's UPDATE even though the bit already reads 1.
    with inbox._db(write=True) as db:
        db.execute("UPDATE channel SET failed=1")
    beat(clock, inbox)
    blocked(tracker)
    assert marker(inbox) == 1
    assert history(inbox) == [(0, 2, 0)]
    recover(clock, inbox, tracker)
    assert history(inbox) == [(0, 2, 1)]


@pytest.mark.parametrize("state", ["busy", "waiting", "claimed", "unknown"])
def test_unsettled_work_blocks_even_after_idle_time(tmp_path, clock, state):
    inbox = make_inbox(tmp_path)
    tracker = FailureTracker(inbox)
    assert tracker.observe(OWNER) is False
    if state != "busy":
        key = inbox.receive("message", {"event_id": "id"})
        if state != "waiting":
            inbox.claim()
        if state == "unknown":
            inbox.settle(key, confirmed=False)
    for _ in range(5):
        beat(clock, inbox, busy=state == "busy")
        blocked(tracker)
    assert marker(inbox) == 1
    if state != "busy":
        assert inbox.phase(key) == state


@pytest.mark.parametrize("state", ["unchanged", "expired", "wrong_lock", "disconnected", "restart", "lost_fragment"])
def test_untrusted_or_stale_samples_cannot_finish_prior_observation(tmp_path, clock, state):
    inbox = make_inbox(tmp_path)
    tracker = FailureTracker(inbox)
    assert tracker.observe(OWNER) is False
    beat(clock, inbox)
    assert tracker.observe(OWNER) is False
    clock.now += 1.1
    if state == "expired":
        clock.now += 5
    elif state == "wrong_lock":
        inbox.heartbeat(OWNER)
    elif state == "disconnected":
        inbox.heartbeat(None)
    elif state in ("restart", "lost_fragment"):
        if state == "lost_fragment":
            inbox.record_busy(True)
        inbox.initialize()
        inbox.heartbeat(OWNER + 1)
    blocked(tracker, OWNER + 1 if state in ("wrong_lock", "restart", "lost_fragment") else OWNER)
    if state in ("restart", "lost_fragment"):
        for _ in range(4):
            beat(clock, inbox, owner=OWNER + 1)
            blocked(tracker, OWNER + 1)
    assert marker(inbox) == 1


@pytest.mark.parametrize("state", ["never_received", "pending", "missing_after_delivery", "partial_history"])
def test_wechat_receipt_evidence(tmp_path, clock, state):
    inbox = make_inbox(tmp_path, "wechat")
    tracker = FailureTracker(inbox)
    journal = ReceiptJournal(tmp_path)
    if state == "never_received":
        recover(clock, inbox, tracker)
        assert not journal.path.exists()
        return
    if state == "pending":
        journal.claim("test-device", "id")
    else:
        if state == "partial_history":
            prior = inbox.receive("device", {"event_id": "prior"})
            inbox.claim()
            inbox.settle(prior, confirmed=True)
            journal.confirm(journal.claim("test-device", "prior"))
        key = inbox.receive("device", {"event_id": "id"})
        inbox.claim()
        inbox.settle(key, confirmed=True)
    for _ in range(5):
        beat(clock, inbox)
        blocked(tracker)
    assert marker(inbox) == 1
    assert journal.outstanding() == int(state == "pending")


@pytest.mark.parametrize("adopt", [False, True])
def test_legacy_fault_only_adopted_by_explicit_live_upgrade(tmp_path, clock, adopt):
    inbox = Inbox(tmp_path / "gateway", "test application", "offline", channel="feishu", kinds=("message",))
    inbox.directory.mkdir(mode=0o700)
    inbox.path.touch(mode=0o600)
    with inbox._db(write=True) as db:
        db.execute("""CREATE TABLE channel(
            singleton INTEGER PRIMARY KEY, protocol INTEGER, app BLOB, owner INTEGER, pid INTEGER,
            born TEXT, stamp REAL, failed INTEGER DEFAULT 0, busy INTEGER DEFAULT 0)""")
        db.execute("CREATE TABLE deliveries(event BLOB PRIMARY KEY, fingerprint BLOB, body BLOB, phase TEXT)")
        db.execute("INSERT INTO channel(singleton,protocol,app) VALUES (1,1,?)", (inbox._identity,))
    inbox.heartbeat(OWNER)
    inbox.record_failure()
    with inbox._db(write=True) as db:
        install(db, adopt_legacy=adopt)
        install(db, adopt_legacy=True)  # Reinstall cannot retroactively adopt an orphan.
    assert marker(inbox) == 1
    tracker = FailureTracker(inbox)
    if adopt:
        recover(clock, inbox, tracker)
        with inbox._db(write=True) as db:
            install(db, adopt_legacy=True)
        assert marker(inbox) == 0 and inbox.claim() is None
        assert history(inbox) == [(1, 1, 1)]
    else:
        for _ in range(4):
            beat(clock, inbox)
            blocked(tracker)
        assert marker(inbox) == 1


@pytest.mark.parametrize("change", ["failure", "busy", "arrival"])
def test_race_between_observation_and_write_cannot_clear_fault(tmp_path, clock, monkeypatch, change):
    inbox = make_inbox(tmp_path)
    tracker = FailureTracker(inbox)
    assert tracker.observe(OWNER) is False
    beat(clock, inbox)
    assert tracker.observe(OWNER) is False
    beat(clock, inbox)
    original = inbox._db
    raced = []

    @contextmanager
    def interleave(*, write=False):
        if write and not raced:
            raced.append(change)
            if change == "failure":
                inbox.record_failure()
            elif change == "busy":
                inbox.record_busy(True)
                inbox.record_busy(False)
            else:
                inbox.receive("message", {"event_id": "racing-inbound"})
        with original(write=write) as db:
            yield db

    monkeypatch.setattr(inbox, "_db", interleave)
    blocked(tracker)
    assert raced == [change] and marker(inbox) == 1
    assert inbox.snapshot().waiting == int(change == "arrival")


def test_an_old_first_heartbeat_cannot_shorten_the_observation_period(tmp_path, clock):
    inbox = make_inbox(tmp_path)
    tracker = FailureTracker(inbox)
    clock.now += 2.5  # Delayed reader sees a still-valid heartbeat predating its own first check.
    assert tracker.observe(OWNER) is False
    for _ in range(2):
        clock.now += 0.5
        inbox.heartbeat(OWNER)
        assert tracker.observe(OWNER) is False
    assert marker(inbox) == 1
    recover(clock, inbox, tracker)


def test_repeated_reads_of_same_heartbeat_do_not_count_as_new_samples(tmp_path, clock):
    inbox = make_inbox(tmp_path)
    tracker = FailureTracker(inbox)
    assert tracker.observe(OWNER) is False
    for _ in range(4):
        clock.now += 0.4
        assert tracker.observe(OWNER) is False
    beat(clock, inbox)  # Enough elapsed time but only two distinct heartbeats.
    assert tracker.observe(OWNER) is False
    assert marker(inbox) == 1
    recover(clock, inbox, tracker)


def test_failed_retirement_rolls_back_audit_update_and_can_be_reobserved(tmp_path, clock):
    inbox = make_inbox(tmp_path)
    tracker = FailureTracker(inbox)
    with inbox._db(write=True) as db:
        db.execute("""CREATE TRIGGER reject_clear BEFORE UPDATE OF failed ON channel
                      WHEN NEW.failed=0 BEGIN SELECT RAISE(ABORT,'synthetic write error'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic write error"):
        recover(clock, inbox, tracker)
    assert marker(inbox) == 1
    assert history(inbox) == [(0, 1, 0)]
    with inbox._db(write=True) as db:
        db.execute("DROP TRIGGER reject_clear")
    recover(clock, inbox, tracker)
    assert history(inbox) == [(0, 1, 1)]


def test_only_active_reader_with_both_leases_can_recover(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import Mock
    from agent.channel_reader import ChannelReader
    from agent.release_activity import admission

    box = make_inbox(tmp_path)
    lease = Mock()
    reader = ChannelReader(box, None, lease, name="feishu", observe=None, deliver=None, connected=Mock())
    reader.check = Mock(side_effect=box.snapshot)
    lease.check.side_effect = RuntimeError("lost Agent lease")
    with pytest.raises(RuntimeError, match="lost Agent lease"):
        reader._observe_failure()
    reader.check.assert_not_called()
    lease.check.side_effect = None

    async def exercise():
        assert admission.freeze() == {}
        reader.start()
        try:
            await asyncio.sleep(0.3)
            reader.check.assert_not_called()
            assert marker(box) == 1
        finally:
            admission.thaw()
        try:
            for _ in range(6):
                box.heartbeat(OWNER)
                await asyncio.sleep(1.05)
                if not marker(box):
                    break
            assert not marker(box)
            assert reader.check.call_count >= 3
            assert history(box) == [(0, 1, 1)]
        finally:
            await reader.stop()

    asyncio.run(exercise())
