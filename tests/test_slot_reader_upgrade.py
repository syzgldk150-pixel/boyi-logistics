"""Only one explicitly reviewed pair of whole v2 boot kits may coexist."""
from __future__ import annotations

import os
import shutil
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.slots import host, runtime_build, runtime_identity as runtime
from deploy.slots.coordinator import atomic_json
from shared.release_slot import ReleaseBlocked, SlotIdentity
from tests.test_slot_runtime_builds import REPO, _encoded, _readers, _sha
from tests.test_slot_runtime_lifecycle import A, B, C, _advance, _platform
from tests.test_slot_sqlite_runtime import _locks, _snapshot


SLOTS = runtime.POLICY.parent


def reviewed_kits():
    # These fixtures are built from reviewed sources, never from installed bytes.
    original = {name: (REPO / SLOTS / name).read_bytes() for name in runtime.BOOT_FILES}
    updated = {name: data + b"\n# reviewed successor\n" for name, data in original.items()}
    pair = tuple(_sha(_encoded({k: _sha(v) for k, v in kit.items()})) for kit in (original, updated))
    return original, updated, pair


def write_kit(folder, kit):
    for name, data in kit.items():
        (folder / name).write_bytes(data)


def reviewed_controller(home, monkeypatch):
    """Supply the same reviewed controller to the test host and real builder child."""
    from tests import test_slot_runtime_lifecycle as lifecycle

    folder = home / "reviewed-controller"
    for pattern in ("agent/deploy/*.py", "agent/deploy/slots/*.py", "agent/deploy/v4/*.py",
                    "agent/scripts/verify_locked_environment.py", "shared/release_slot.py"):
        for source in REPO.glob(pattern):
            path = folder / source.relative_to(REPO)
            path.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(source, path)
    old, new, pair = reviewed_kits()
    controller = folder / SLOTS / "host.py"
    source = controller.read_text()
    assert source.count("APPROVED_BOOT_PAIR = ()") == 1
    controller.write_text(source.replace("APPROVED_BOOT_PAIR = ()", f"APPROVED_BOOT_PAIR = {pair!r}"))
    monkeypatch.setattr(lifecycle, "REPO", folder)
    monkeypatch.setattr(host, "APPROVED_BOOT_PAIR", pair)
    monkeypatch.setattr(host, "__file__", str(controller))
    return controller, old, new


@pytest.fixture
def transition(tmp_path, monkeypatch):
    releases = tmp_path / "releases"
    stage = tmp_path / ".boyi-deploy/stage"
    current, previous = releases / B, releases / A
    control = _readers(tmp_path, current, previous, stage)
    old, new, pair = reviewed_kits()
    write_kit(stage / SLOTS, new)
    for tree in (stage, current, previous):
        (tree / runtime.POLICY).write_bytes(_encoded(dict(protocol=2, manifest_sha256="d" * 64)))
        locks = _locks(tmp_path, (tree, tree))
    before = {s: SlotIdentity(s, "B", B, "active", control, 2) for s in ("agent", "console")}
    after = _advance(before, C)
    prior = {s: dict(service=s, slot="A", sha=A, epoch=1) for s in before}
    active = {s: t.target() for s, t in before.items()}
    atomic_json(control / "current.json", active)
    atomic_json(control / "previous.json", prior)
    atomic_json(control / "handover.json", dict(old=prior, new=active, scope="shared", epoch=2, phase="complete"))
    monkeypatch.setattr(host, "HOME", tmp_path)
    monkeypatch.setattr(host, "ROOT", control)
    monkeypatch.setattr(host, "RELEASES", releases)
    monkeypatch.setattr(host, "APPROVED_BOOT_PAIR", pair)
    venv = tmp_path / ".boyi-venvs" / ("runtime-deps-v2-" + "d" * 64 + "-" + "0" * 32)
    checker = Mock(python=venv / "bin/python")
    checker.select_runtime.return_value = SimpleNamespace(locks=tuple(locks.items()))
    monkeypatch.setattr(runtime_build, "Host", lambda *_: checker)

    def preflight(scope="shared"):
        return runtime_build.verify_controllers(tmp_path, stage, "publish", scope, "d" * 64, locks)

    return SimpleNamespace(stage=stage, current=current, previous=previous, control=control,
                           new=new, old=old, pair=pair, before=before, after=after, venv=venv, preflight=preflight)


@pytest.mark.parametrize("new_installed", [False, True])
def test_reviewed_pair_preflight_rollback_and_recovery(tmp_path, transition, new_installed):
    job = transition
    if new_installed:
        write_kit(job.control, job.new)
    before = _snapshot(tmp_path)
    assert job.preflight() is None
    assert _snapshot(tmp_path) == before
    job.stage.rename(host.RELEASES / C)
    snapshot = _snapshot(tmp_path)
    reader = _platform()
    reader.python = job.venv / "bin/python"
    reader.select_runtime = reader.verify_rollback_environment = Mock()
    reader.verify_recovery(job.before, job.after)
    reader.verify_recovery(job.after, job.before)
    assert not reader._migration.called
    reader.prepare(job.after, _advance(job.after, B), ("agent", "console"))
    assert reader._migration.call_count == 2 and not reader.start.called
    assert _snapshot(tmp_path) == snapshot


@pytest.mark.parametrize("fault", [
    "no_approval", "duplicate", "extra", "unpinned", "malformed", "installed_splice", "candidate_splice",
    "previous", "different_controller", "protocol_only", "legacy", "hardlink", "symlink", "writable", "agent", "console",
])
def test_unknown_or_incomplete_transition_stops_before_build(tmp_path, monkeypatch, transition, fault):
    job = transition
    a, b = job.pair
    pairs = {"no_approval": (), "duplicate": (a, a), "extra": (a, b, "e" * 64),
             "unpinned": ("e" * 64, b), "malformed": (a, "*")}
    if fault in pairs:
        monkeypatch.setattr(host, "APPROVED_BOOT_PAIR", pairs[fault])
    elif fault == "installed_splice":
        (job.control / "sqlite_runtime.py").write_bytes(job.new["sqlite_runtime.py"])
    elif fault == "candidate_splice":
        (job.stage / SLOTS / "launch.py").write_bytes(job.old["launch.py"])
    elif fault == "previous":
        (job.previous / SLOTS / "launch.py").write_bytes(b"# unapproved\n")
    elif fault == "different_controller":
        (job.previous / SLOTS / "host.py").write_bytes((job.previous / SLOTS / "host.py").read_bytes() + b"\n")
    elif fault == "protocol_only":
        (job.current / SLOTS / "host.py").write_text("RUNTIME_PROTOCOL = 2\n")
    elif fault == "legacy":
        (job.previous / runtime.POLICY).write_bytes(_encoded(dict(protocol=1)))
    elif fault == "hardlink":
        os.link(job.control / "launch.py", tmp_path / "alias")
    elif fault == "symlink":
        path = job.control / "launch.py"
        path.unlink()
        path.symlink_to(job.current / SLOTS / "launch.py")
    elif fault == "writable":
        (job.control / "launch.py").chmod(0o666)
    scoped = fault in ("agent", "console")
    snapshot = _snapshot(tmp_path)
    expected = "runtime_requires_shared" if scoped else "runtime_upgrade_required"
    with pytest.raises((ValueError, ReleaseBlocked), match=f"^{expected}$"):
        job.preflight(fault if scoped else "shared")
    assert _snapshot(tmp_path) == snapshot


def test_same_kit_single_service_and_removing_the_approval(tmp_path, monkeypatch, transition):
    job = transition
    write_kit(job.stage / SLOTS, job.old)
    write_kit(job.previous / SLOTS, job.new)
    snapshot = _snapshot(tmp_path)
    for scope in ("agent", "console"):
        assert job.preflight(scope) == job.venv
    monkeypatch.setattr(host, "APPROVED_BOOT_PAIR", ())
    with pytest.raises(ReleaseBlocked, match="^runtime_upgrade_required$"):
        job.preflight()
    assert _snapshot(tmp_path) == snapshot
    write_kit(job.previous / SLOTS, job.old)
    assert job.preflight() is None


def test_installed_drift_rechecked_before_materializing_and_resolving(tmp_path, monkeypatch, transition):
    job = transition
    job.preflight()
    (job.control / "runtime_identity.py").write_bytes(job.new["runtime_identity.py"])
    store = Mock(side_effect=AssertionError("unreviewed transition reached materialization"))
    monkeypatch.setattr(host, "materialize", store)
    reader = _platform(job.stage, C, job.venv)
    reader.python = job.venv / "bin/python"
    reader.select_runtime = reader.verify_rollback_environment = Mock()
    snapshot = _snapshot(tmp_path)
    with pytest.raises(ReleaseBlocked, match="^runtime_upgrade_required$"):
        reader.prepare(job.before, job.after, ("agent", "console"))
    assert _snapshot(tmp_path) == snapshot and not store.called
    job.stage.rename(host.RELEASES / C)
    snapshot = _snapshot(tmp_path)
    with pytest.raises(ReleaseBlocked, match="^runtime_upgrade_required$"):
        reader.verify_recovery(job.before, job.after)
    assert not reader._migration.called and not reader.start.called and _snapshot(tmp_path) == snapshot
