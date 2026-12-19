"""Online v1 incident migration with two private SQLite inboxes and simulated services."""
from __future__ import annotations

from contextlib import contextmanager
import os
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.channel_inbox import GatewayUnavailable, Inbox
from agent.wechat_bot.receipts import ReceiptJournal
from scripts import upgrade_channel_history as upgrade
from shared.release_slot import ReleaseBlocked


@pytest.fixture
def rig(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(time, "monotonic", lambda: clock.now)
    owners = {"feishu": 41, "wechat": 53}
    pids = dict.fromkeys(owners, os.getpid())
    systemd = dict(pids)
    inboxes = {}
    for name, owner in owners.items():
        directory = tmp_path / name
        directory.mkdir(mode=0o700)
        inbox = Inbox(directory / "gateway", "test app", "offline", channel=name, kinds=("message",))
        inbox.initialize()
        inbox.heartbeat(owner)
        inbox.record_failure()
        inboxes[name] = inbox

    def show(*args):
        assert args[:2] == ("systemctl", "show") and args[3:] == ("-p", "MainPID", "--value")
        return str({f"boyi-{name}-gateway.service": pid for name, pid in systemd.items()}[args[2]])

    monkeypatch.setattr(upgrade, "run", show)
    locks = {upgrade.bot._LEASE_NAME: "feishu", upgrade.wechat.LEASE_NAME: "wechat"}
    cursor = Mock()

    def execute(statement, params):
        assert "IS_USED_LOCK" in statement
        cursor.fetchone.return_value = {"gateway_owner": owners[locks[params[0]]]}

    cursor.execute.side_effect = execute
    slots = {key: SimpleNamespace(address=key) for key in ("agent", "console")}
    manager = Mock()
    manager.current.return_value = slots
    manager.status = {"agent": {"waiting": 0, "evidence": {"channel_modes": 3}}, "console": {"waiting": 0}}
    extra = {}

    def inspect(target, state, *, idle):
        assert state == "active" and idle == (target.address == "console")
        if target.address == "agent":
            counts = {name + "_inbox_unverified": box.snapshot().unfinished for name, box in inboxes.items()}
            manager.status["agent"]["blockers"] = {k: n for k, n in {**counts, **extra}.items() if n}

    manager._inspect.side_effect = inspect
    tick = Mock()

    def sleep(delay):
        clock.now += delay
        tick()
        for name, box in inboxes.items():
            box.heartbeat(owners[name])

    monkeypatch.setattr(upgrade, "time", SimpleNamespace(sleep=sleep))

    def run(*, apply=True):
        upgrade.upgrade(manager, slots, pids, inboxes, cursor, apply=apply)

    return SimpleNamespace(run=run, inboxes=inboxes, manager=manager, systemd=systemd,
                           owners=owners, extra=extra, tick=tick, cursor=cursor)


def files(rig):
    return {p: (p.stat().st_mtime_ns, p.read_bytes())
            for box in rig.inboxes.values() for p in box.directory.parent.rglob("*") if p.is_file()}


def test_read_only_checks_both_owners_without_schema_or_flag_changes(rig, capsys):
    before = files(rig)
    rig.run(apply=False)
    assert files(rig) == before
    assert rig.cursor.execute.call_count == 2
    rig.tick.assert_not_called()
    assert "channel_history=verified pending=feishu,wechat" in capsys.readouterr().out


def test_upgrade_rechecks_both_receivers_and_is_repeatable_without_replaying(rig, capsys):
    box = rig.inboxes["feishu"]
    event = {"event_id": "example"}
    key = box.receive("message", event)
    box.claim()
    box.settle(key, confirmed=True)
    rig.run()
    output = capsys.readouterr().out
    assert output.count("channel_history=archived") == 2
    assert "channel_history=complete" in output
    assert rig.tick.call_count >= 3
    rig.run()
    assert "channel_history=archived" not in capsys.readouterr().out
    for inbox in rig.inboxes.values():
        assert inbox.snapshot().unfinished == 0
        with inbox._db() as db:
            assert db.execute("SELECT legacy,marks,archived_utc IS NOT NULL FROM channel_incidents").fetchall() == [
                (1, 1, 1)
            ]
    assert box.receive("message", event) == key and box.phase(key) == "done" and box.claim() is None


@pytest.mark.parametrize("issue", ["slot", "mode", "agent_waiting", "console_waiting", "business", "lock", "receipt"])
def test_unverified_or_busy_service_is_rejected_before_installation(rig, issue):
    if issue == "slot":
        rig.manager.current.return_value = {}
    elif issue == "mode":
        rig.manager.status["agent"]["evidence"]["channel_modes"] = 1
    elif issue.endswith("_waiting"):
        rig.manager.status[issue.split("_")[0]]["waiting"] = 1
    elif issue == "business":
        rig.extra["voice_live"] = 1
    elif issue == "lock":
        rig.owners["wechat"] += 1  # MySQL changed before the receiver heartbeat.
    else:
        ReceiptJournal(rig.inboxes["wechat"].directory.parent).claim("example-device", "id")
    before = files(rig)
    with pytest.raises((ReleaseBlocked, GatewayUnavailable)):
        rig.run()
    assert files(rig) == before


@pytest.mark.parametrize("issue", ["busy", "claimed", "unknown", "waiting"])
def test_one_unverified_is_not_proof_of_one_historical_fault(rig, issue):
    box = rig.inboxes["feishu"]
    if issue == "busy":
        box.record_busy(True)
    else:
        key = box.receive("message", {"event_id": "new"})
        if issue != "waiting":
            box.claim()
        if issue == "unknown":
            box.settle(key, confirmed=False)
    if issue != "waiting":
        with box._db(write=True) as db:
            db.execute("UPDATE channel SET failed=0")
    assert box.snapshot().unfinished == 1
    before = files(rig)
    with pytest.raises(ReleaseBlocked, match="inbox_changed|delivery_unfinished"):
        rig.run()
    assert files(rig) == before


@pytest.mark.parametrize("change", ["owner", "pid", "business", "new_failure"])
def test_receiver_or_activity_change_during_sampling_blocks_completion(rig, change, capsys):
    def drift():
        if change == "owner":
            rig.owners["wechat"] += 1  # Even the new heartbeat agrees with the new MySQL owner.
        elif change == "pid":
            rig.systemd["feishu"] += 1
        elif change == "business":
            rig.extra["preview_confirmation"] = 1
        else:
            rig.inboxes["feishu"].record_failure()

    rig.tick.side_effect = drift
    with pytest.raises(ReleaseBlocked, match="receiver_changed|business_or_channel_changed|receiver_not_stable"):
        rig.run()
    assert "channel_history=complete" not in capsys.readouterr().out
    assert rig.inboxes["feishu"].snapshot().unfinished == 1


def test_verify_to_install_race_rechecks_idle_inside_write_transaction(rig, monkeypatch):
    box = rig.inboxes["feishu"]
    original = box._db
    fired = False

    @contextmanager
    def interleave(*, write=False):
        nonlocal fired
        if write and not fired:
            fired = True
            box.record_busy(True)
        with original(write=write) as db:
            yield db

    monkeypatch.setattr(box, "_db", interleave)
    with pytest.raises(ReleaseBlocked, match="inbox_changed"):
        rig.run()
    assert fired and box.snapshot().unfinished == 2
    with box._db() as db:
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='channel_incidents'").fetchone() is None


def test_divergent_second_schema_rejects_upgrade_before_first_write(rig):
    with rig.inboxes["wechat"]._db(write=True) as db:
        db.execute("CREATE TABLE channel_incidents(id INTEGER PRIMARY KEY)")
    before = files(rig)
    with pytest.raises(GatewayUnavailable, match="Incompatible incident journal"):
        rig.run()
    assert files(rig) == before


def test_one_legacy_fault_does_not_invent_one_on_the_other_channel(rig):
    with rig.inboxes["wechat"]._db(write=True) as db:
        db.execute("UPDATE channel SET failed=0")
    rig.run()
    for name, box in rig.inboxes.items():
        with box._db() as db:
            assert db.execute("SELECT COUNT(*) FROM channel_incidents").fetchone() == (int(name == "feishu"),)
        assert box.snapshot().unfinished == 0
