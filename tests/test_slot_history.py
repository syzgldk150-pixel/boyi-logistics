"""One verified history for rollback selection, admission and terminal replies."""
from contextlib import nullcontext
import hashlib
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.slots import cli, coordinator, runtime_build
from deploy.slots.coordinator import Coordinator, atomic_json, read_json
from shared.release_slot import ReleaseBlocked


def _pair(letter, epoch):
    return {name: dict(service=name, sha=letter * 40, slot="A" if epoch % 2 else "B", epoch=epoch)
            for name in ("agent", "console")}


@pytest.fixture
def installed(tmp_path, monkeypatch):
    root = tmp_path / ".boyi-deploy/v3"
    root.mkdir(mode=0o700, parents=True)
    monkeypatch.setattr(cli, "ROOT", root)
    platform = Mock(minimum_mib=None, memory_stats={})
    platform.watch_memory.return_value = nullcontext()
    platform.independent_snapshot.return_value = "a" * 64
    platform.prepare.side_effect = ReleaseBlocked("stop_at_prepare")
    manager = Coordinator(root, platform)
    old, active = _pair("a", 3), _pair("b", 4)
    atomic_json(manager.previous, old)
    atomic_json(manager.registry, active)
    atomic_json(manager.journal, dict(phase="complete", old=old, new=active, epoch=4, scope="shared"))
    status = Mock(return_value=dict(pid=8, boot="boot", state="active", revision=1,
                                    blockers={}, accepting=True, waiting=0))
    monkeypatch.setattr(coordinator, "slot_request", status)
    return manager


def _files(manager):
    return {p.name: (p.lstat().st_ino, p.read_bytes()) for p in manager.root.iterdir()}


def _execute(manager, operation):
    cli.execute(SimpleNamespace(operation=operation, scope="console", sha=None), manager)


@pytest.mark.parametrize("operation", ["rollback", "resolve", "publish"])
@pytest.mark.parametrize("fault", [
    "previous_changed", "previous_missing", "current_changed", "journal_missing", "aborted_drift",
    "legacy_aborted", "wrong_epoch", "wrong_scope", "wrong_slot", "bool_epoch", "malformed",
])
def test_history_drift_prevents_new_work_and_success(installed, operation, fault, capsys):
    manager = installed
    record = read_json(manager.journal)
    if fault == "previous_changed":
        atomic_json(manager.previous, _pair("c", 3))
    elif fault == "previous_missing":
        manager.previous.unlink()
    elif fault == "current_changed":
        atomic_json(manager.registry, _pair("c", 4))
    elif fault == "journal_missing":
        manager.journal.unlink()
    elif fault in ("aborted_drift", "legacy_aborted"):
        aborted = dict(phase="aborted", old=record["new"], new=_pair("c", 5), epoch=5, scope="shared")
        if fault == "aborted_drift":
            aborted["previous_before"] = record["old"]
            atomic_json(manager.previous, _pair("c", 3))
        atomic_json(manager.journal, aborted)
    elif fault == "malformed":
        manager.previous.write_bytes(b"{")
    else:
        if fault == "wrong_epoch":
            record["epoch"] = 5
        elif fault == "wrong_scope":
            record["scope"] = "agent"
        elif fault == "wrong_slot":
            record["new"]["agent"]["slot"] = "A"
        elif fault == "bool_epoch":
            record["old"]["agent"]["epoch"] = True
        atomic_json(manager.journal, record)
        atomic_json(manager.previous, record["old"])
        atomic_json(manager.registry, record["new"])
    before = _files(manager)
    with pytest.raises(ReleaseBlocked, match="registry_changed"):
        if operation == "publish":
            runtime_build.verify_controllers(manager.root.parent.parent, manager.root, "publish", "shared", None, {})
        else:
            _execute(manager, operation)
    assert _files(manager) == before
    assert not coordinator.slot_request.called
    for method in ("prepare", "start", "stop", "route", "independent_snapshot", "verify_recovery"):
        getattr(manager.platform, method).assert_not_called()
    output = capsys.readouterr().out
    assert "slot_transaction=" not in output and "slot_registry=" not in output


@pytest.mark.parametrize("fault", ["previous", "current", "journal"])
def test_history_change_during_rollback_preflight_cannot_redirect_or_overwrite_it(installed, fault):
    manager = installed
    original = read_json(manager.previous)
    observed = {}

    def drift(before, after):
        assert {k: target.sha for k, target in after.items()} == {k: v["sha"] for k, v in original.items()}
        if fault == "previous":
            atomic_json(manager.previous, _pair("f", 3))
        elif fault == "current":
            atomic_json(manager.registry, _pair("f", 4))
        else:
            atomic_json(manager.journal, dict(read_json(manager.journal), phase="routing"))
        observed.update(_files(manager))
        return "a" * 64

    manager.platform.independent_snapshot.side_effect = drift
    with pytest.raises(ReleaseBlocked, match="registry_changed|handover_needs_verification"):
        _execute(manager, "rollback")
    assert _files(manager) == observed
    manager.platform.prepare.assert_not_called()
    manager.platform.start.assert_not_called()


def test_aborted_attempt_preserves_proven_rollback_pair_across_restarts(installed, capsys):
    manager = installed
    original = read_json(manager.previous)
    active = read_json(manager.registry)
    for _ in range(2):
        with pytest.raises(ReleaseBlocked, match="stop_at_prepare"):
            _execute(manager, "rollback")
        record = read_json(manager.journal)
        assert record["phase"] == "aborted" and record["old"] == active
        assert record["previous_before"] == original == read_json(manager.previous)
        assert record["new"] == _pair("a", 5)
        assert manager.platform.prepare.call_args.args[2] == ("agent", "console")
        assert read_json(manager.registry) == active
        manager = Coordinator(manager.root, manager.platform)
        before = _files(manager)
        _execute(manager, "resolve")
        output = capsys.readouterr().out
        assert "slot_transaction=aborted" in output
        assert "slot_registry=" + hashlib.sha256(manager.registry.read_bytes()).hexdigest() in output
        assert _files(manager) == before
    atomic_json(manager.previous, _pair("f", 3))
    with pytest.raises(ReleaseBlocked, match="registry_changed"):
        manager.resolve()
    manager.platform.start.assert_not_called()


@pytest.mark.parametrize("initial", ["valid", "split", "wrong_slot", "prior", "later"])
def test_only_provisioned_pair_is_allowed_without_history(installed, initial):
    manager = installed
    manager.journal.unlink()
    if initial != "prior":
        manager.previous.unlink()
    active = _pair("a", 1 if initial != "later" else 3)
    if initial == "split":
        active["agent"]["sha"] = "c" * 40
    elif initial == "wrong_slot":
        active["console"]["slot"] = "B"
    atomic_json(manager.registry, active)
    before = _files(manager)
    with pytest.raises(ReleaseBlocked, match="nothing_to_rollback" if initial == "valid" else "registry_changed"):
        _execute(manager, "rollback")
    assert before == _files(manager)
    if initial == "valid":
        with pytest.raises(ReleaseBlocked, match="stop_at_prepare"):
            manager.run("d" * 40, "shared")
        assert manager.resolve()["previous_before"] is None
        assert not manager.previous.exists()
        old_style = read_json(manager.journal)
        del old_style["previous_before"]
        atomic_json(manager.journal, old_style)
        assert manager.resolve() == old_style
        atomic_json(manager.previous, _pair("f", 1))
        with pytest.raises(ReleaseBlocked, match="registry_changed"):
            manager.resolve()
    else:
        manager.platform.prepare.assert_not_called()


@pytest.mark.parametrize("fault", ["linked", "alias", "duplicate", "null"])
def test_untrusted_history_is_never_accepted_as_missing_or_complete(installed, fault):
    manager = installed
    path = manager.previous
    if fault == "linked":
        path.symlink_to(path.rename(manager.root / "untrusted"))
    elif fault == "alias":
        os.link(path, manager.root / "alias")
    elif fault == "duplicate":
        path.write_bytes(b'{"agent":null,' + path.read_bytes()[1:])
    else:
        path.write_bytes(b"null")
    before = _files(manager)
    for operation in ("resolve", "rollback", "versions"):
        with pytest.raises(ReleaseBlocked, match="registry_changed|unsafe_journal"):
            _execute(manager, operation)
    assert _files(manager) == before and not coordinator.slot_request.called
    manager.platform.prepare.assert_not_called()


def test_terminal_reply_must_match_history_at_reporting_time(installed, monkeypatch, capsys):
    manager = installed
    resolve = manager.resolve

    def drift():
        result = resolve()
        atomic_json(manager.registry, _pair("c", 4))
        return result

    monkeypatch.setattr(manager, "resolve", drift)
    with pytest.raises(ReleaseBlocked, match="registry_changed"):
        _execute(manager, "resolve")
    assert "slot_transaction=" not in capsys.readouterr().out
    assert not manager.platform.method_calls


def test_completed_legacy_journal_can_be_confirmed_without_side_effects(installed, capsys):
    manager = installed
    before = _files(manager)
    _execute(manager, "resolve")
    out = capsys.readouterr().out
    assert "slot_transaction=complete" in out and "slot_scope=shared" in out
    assert "slot_registry=" + hashlib.sha256(manager.registry.read_bytes()).hexdigest() in out
    assert not manager.platform.method_calls and _files(manager) == before
