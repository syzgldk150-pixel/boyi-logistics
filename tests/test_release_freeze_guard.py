"""Exercise a late poll with real Unix sockets, without starting any business services."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.slots import cli, coordinator
from shared import release_slot as slot


@pytest.fixture
def running_slot():
    # Unix domain sockets need a short path even in a nested verification checkout.
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)
        target = slot.SlotIdentity("agent", "A", "a" * 40, "active", path, 1)
        busy = {}
        actions = []
        ctl = slot.SlotControl(target, blockers=lambda: busy.copy(), transition=actions.append)
        ctl.start()
        try:
            manager = coordinator.Coordinator(path, Mock())
            manager.status = {target.address: slot.slot_request(target)}
            yield manager, target, busy, actions, ctl
        finally:
            ctl.close()


def test_late_poll_finishes_before_freeze_with_no_replay(running_slot, monkeypatch):
    manager, target, busy, actions, ctl = running_slot
    busy.update(driver_job=1, scheduler_jobs=1)
    observations = []

    def finish(seconds):
        assert ctl.accepting and not actions
        observations.append(seconds)
        if len(observations) == 2:
            busy.clear()

    monkeypatch.setattr(slot, "time", SimpleNamespace(sleep=finish))
    result = manager._do(target, "freeze")
    assert result["state"] == "frozen" and result["revision"] == 1
    assert observations == [.1, .1] and actions == ["freeze"] and manager.failure is None


@pytest.mark.parametrize("extra", [
    {}, {"feishu_send": 1}, {"tms_monitor": 1}, {"scheduler_jobs": 2},
    {"voice_calls": 1}, {"untrusted_field": 1}, {"ocr_pending_rows": 1}, {"direct_active": 1},
    {"execution_leases": 1}, {"feishu_inbox_unverified": 1}, {"wechat_inbox_unverified": 1},
])
def test_no_busy_transition_and_only_safe_evidence(running_slot, extra, monkeypatch, capsys):
    manager, target, busy, actions, ctl = running_slot
    busy.update(driver_job=1, scheduler_jobs=1)
    busy.update(extra)
    pause = Mock()
    monkeypatch.setattr(slot, "time", SimpleNamespace(sleep=pause))
    with pytest.raises(slot.SlotRefused, match="slot_busy"):
        manager._do(target, "freeze")
    assert pause.call_count == (0 if extra else 3)
    assert ctl.accepting and not actions and slot.slot_request(target)["revision"] == 0
    cli.report_failure(manager)
    line = capsys.readouterr().out
    assert "slot_failure service=agent action=freeze reason=slot_busy counts=" in line
    assert "driver_job:1" in line and "untrusted_field" not in line
    if "untrusted_field" in extra:
        assert "other:1" in line


def test_new_work_during_poll_wait_vetoes_freeze_immediately(running_slot, monkeypatch):
    manager, target, busy, actions, ctl = running_slot
    busy.update(driver_job=1, scheduler_jobs=1)
    pause = Mock(side_effect=lambda _: busy.update(feishu_send=1))
    monkeypatch.setattr(slot, "time", SimpleNamespace(sleep=pause))
    with pytest.raises(slot.SlotRefused, match="slot_busy"):
        manager._do(target, "freeze")
    pause.assert_called_once()
    assert ctl.accepting and not actions and manager.failure["counts"]["feishu_send"] == 1


def test_abort_records_original_reason_and_restores_console(monkeypatch, tmp_path):
    services = ("agent", "console")
    before = {s: slot.SlotIdentity(s, "A", "a" * 40, "active", tmp_path, 1) for s in services}
    coordinator.atomic_json(tmp_path / "current.json", coordinator.manifest(before))
    platform = Mock(assert_inactive=Mock())
    platform.independent_snapshot.return_value = "1" * 64
    controls, actions, busy = {}, [], {}

    def start(target):
        def transition(action):
            actions.append((target.service, action))
            if target.service == "console" and action == "freeze":
                busy.update(driver_job=1, scheduler_jobs=1, feishu_send=1)

        controls[target.address] = slot.SlotControl(
            target, transition=transition, evidence=lambda: {"channel_modes": 3},
            blockers=lambda: busy if target == before["agent"] else {},
        )

    def request(target, action="status", *, previous=None, timeout=0):
        return controls[target.address].command(dict(previous or target.target(), action=action))

    for target in before.values():
        start(target)
    platform.start.side_effect = start
    platform.stop.side_effect = lambda t: controls.pop(t.address)
    monkeypatch.setattr(coordinator, "slot_request", request)
    manager = coordinator.Coordinator(tmp_path, platform)
    with pytest.raises(slot.SlotRefused, match="slot_busy"):
        manager.run("b" * 40, "shared")
    record = json.loads(manager.journal.read_text())
    assert record["phase"] == "aborted" and not record["activation_attempts"]
    assert record["failure"] == dict(phase="freezing", service="agent", action="freeze",
                                     reason="slot_busy", counts=busy)
    assert actions == [("console", "freeze"), ("console", "thaw")]
    assert manager.current() == before and all(c.accepting for c in controls.values())
    platform.route.assert_not_called()


def test_refusal_never_becomes_ack_or_leaks_unknown_text(running_slot, monkeypatch):
    manager, target, _, actions, ctl = running_slot
    original = slot._receive

    def invalid_response(reader):
        packet = original(reader)
        if "action" in packet:
            return packet
        return {"error": "arbitrary_message", "counts": {"private_field": 1}}

    monkeypatch.setattr(slot, "_receive", invalid_response)
    with pytest.raises(slot.ReleaseBlocked, match="unconfirmed_control_request"):
        manager._do(target, "freeze")
    assert actions == ["freeze"] and not ctl.accepting
    assert manager.failure == dict(service="agent", action="freeze", reason="unconfirmed_control_request", counts={})
