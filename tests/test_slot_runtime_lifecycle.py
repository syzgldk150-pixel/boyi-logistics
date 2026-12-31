"""Offline bridge → additive build → split SHA → rollback, with real locked interpreters."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import replace
import fcntl
import os
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from deploy.slots import host, provision, release_references as refs, retirement, runtime_build as builder
from deploy.slots import runtime_identity as runtime
from deploy.slots.coordinator import Coordinator, atomic_json, manifest, read_json
from shared.release_slot import ReleaseBlocked, SlotIdentity
from tests.test_slot_runtime_builds import REPO, _artifacts, _base, _encoded, _wheel
from tests.test_slot_sqlite_runtime import PYTHONS, _snapshot


A, B, C = (value * 40 for value in "abc")
# Only redirect the fixed deployment roots to the isolated home. The management
# interpreter, fd 9, controllers, both lock files and the SQLite/pip probes are real.
_PREPARE = """
from pathlib import Path
import os, sys
from deploy.slots import host, runtime_build
home, stage, fd, sha, scope, operation = sys.argv[1:]
host.HOME, host.ROOT, host.RELEASES = Path(home), Path(home)/".boyi-deploy/v3", Path(home)/"releases"
os.dup2(int(fd), 9)
try:
    path = runtime_build.prepare_runtime(Path(stage), sha=sha, scope=scope, operation=operation, home=Path(home))
except (ValueError, RuntimeError) as error:
    print(str(error))
    sys.exit(2)
print(path.name)
"""

_LAUNCH = """
from pathlib import Path
import runpy, sys
root, code, expected = map(Path, sys.argv[1:])
check = runpy.run_path(str(root/"launch.py"))["verified_runtime"]
check.__globals__.update(HOME=root.parent.parent, ROOT=root)
assert check(dict.fromkeys(("agent", "console"), code)) == expected
"""


@contextmanager
def _release_lock():
    with (host.ROOT.parent / "release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield lock


_SAME = ("same", 0, 0, 0)


def _report(agent, console, combined):
    return [
        f"slot_dependency_diff=locked from=current to=candidate scope={scope} "
        f"lock={state} added={added} removed={removed} version_changed={changed}"
        for scope, (state, added, removed, changed) in (
            ("agent", agent), ("console", console), ("combined", combined)
        )
    ]


def _prepare(stage, sha, *, scope="shared", operation="publish", error=None, interpreter=None, lock=None,
             report=None):
    home = host.HOME
    with _release_lock() if lock is None else nullcontext(lock) as held:
        result = subprocess.run(
            [interpreter or home / "agent/.venv/bin/python", "-B", "-c", _PREPARE, home, stage,
             str(held.fileno()), sha, scope, operation],
            pass_fds=(held.fileno(),), cwd=stage, timeout=120, capture_output=True, text=True,
            env={"PYTHONPATH": f"{REPO}:{REPO}/agent", "PATH": "/usr/bin:/bin",
                 "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "PIP_CONFIG_FILE": os.devnull},
        )
    if report is not None:
        lines = [line for line in result.stderr.splitlines() if line.startswith("slot_dependency_diff=")]
        assert lines == report
        assert "slot_dependency_diff=" not in result.stdout
    if error:
        assert result.returncode == 2 and result.stdout.strip() == error
        return
    assert result.returncode == 0, result.stdout
    return home / ".boyi-venvs" / result.stdout.strip().splitlines()[-1]


def _installed(sha, venv):
    subprocess.run([host.HOME / "agent/.venv/bin/python", "-I", "-B", "-c", _LAUNCH, host.ROOT,
                    host.RELEASES / sha, venv], check=True, timeout=20, capture_output=True)


def _kit(stage):
    for name in (*runtime.BOOT_FILES, "host.py", "route.py"):
        target = stage / runtime.POLICY.parent / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / runtime.POLICY.parent / name, target)
    (stage / runtime.POLICY).write_bytes(_encoded(dict(protocol=1)))
    for name in ("agent/deploy/feishu-gateway.service.example", "agent/deploy/wechat-gateway.service.example",
                 "agent/deploy/nginx/boyi.homes.conf"):
        (stage / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / name, stage / name)
    for name in ("agent", "console"):
        (stage / name / (name + ".service")).write_text(
            f"[Service]\nWorkingDirectory={host.HOME}/{name}\nExecStart=fixture\n")
    for name in ("agent/agent/tms_runtime/module.py", "agent/feishu/module.py", "shared/module.py"):
        (stage / name).parent.mkdir(parents=True, exist_ok=True)
        (stage / name).write_text("VER = 1\n")
    (stage / "_manifests").mkdir()
    for name in ("agent", "console", "shared"):
        members = sorted(p.relative_to(stage / name) for p in (stage / name).rglob("*") if p.is_file())
        (stage / "_manifests" / (name + ".txt")).write_text("".join(f"{p}\n" for p in members))


def _platform(stage=None, sha=None, venv=None):
    target = host.Host(stage, sha, venv)
    target.check_resources = Mock()
    target._migration = Mock(return_value="migration_check=ok pending=0")
    target.preflight = Mock()
    target.start = Mock(side_effect=AssertionError("unexpected service start"))
    return target


def _advance(before, sha, names=("agent", "console")):
    epoch = max(t.epoch for t in before.values()) + 1
    return {name: (replace(t, sha=sha, epoch=epoch, slot="A" if t.slot == "B" else "B")
                   if name in names else t) for name, t in before.items()}


def _bootstrap(home, monkeypatch, *, payload=None):
    for module in (host, provision):
        monkeypatch.setattr(module, "HOME", home)
        monkeypatch.setattr(module, "ROOT", home / ".boyi-deploy/v3")
    monkeypatch.setattr(host, "RELEASES", home / "releases")
    for name in ("agent/agent/tms_runtime", "agent/feishu"):
        (home / name).mkdir(parents=True)
    stage, old, _ = _base(home)
    for scope, files in (payload or {}).items():
        for name, data in files.items():
            path = stage / scope / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    _kit(stage)
    pins = ""
    for name in ("agent", "console"):
        wheel = home / f"{name}-1-py3-none-any.whl"
        pins += f"{wheel.as_uri()} --hash=sha256:{_wheel(wheel, name)}\n"
    builder.install(old, dict(python=str(PYTHONS[0])), pins)
    before = _snapshot(old)
    _prepare(stage, A, operation="prepare", error="invalid_management_environment", interpreter=PYTHONS[0])
    assert _prepare(stage, A, operation="prepare", report=[]) == old
    assert not host.ROOT.exists() and before == _snapshot(old)
    provision.prepare(_platform(stage, A, old))
    (stage / "_infrastructure/control").rename(host.ROOT)
    for item in runtime.BOOT_FILES:
        assert (host.ROOT / item).read_bytes() == (stage / runtime.POLICY.parent / item).read_bytes()
    _installed(A, old)
    return stage, old, before


def test_installed_bridge_rebuild_rollback_and_retirement(tmp_path, monkeypatch):
    stage, old, before = _bootstrap(tmp_path, monkeypatch)
    links = [(tmp_path / name / ".venv") for name in ("agent", "console")]
    link_ids = [(p.lstat().st_ino, p.readlink()) for p in links]
    first = {name: SlotIdentity(name, "A", A, "active", host.ROOT, 1) for name in ("agent", "console")}
    assert read_json(host.ROOT / "current.json") == manifest(first)
    (stage / "agent/requirements.lock").write_text("agent==1\nextra==1\n")
    approved = _artifacts(tmp_path, stage, PYTHONS[-1])
    original_meta = (host.RELEASES / A / "release.json").read_bytes()
    _prepare(stage, A, error="release_tree_conflict")
    _prepare(stage, B, scope="agent", error="runtime_requires_shared")
    assert list(old.parent.iterdir()) == [old] and _snapshot(old) == before
    addition = ("changed", 1, 0, 0)
    selected = _prepare(stage, B, report=_report(addition, _SAME, addition))
    assert selected != old and runtime.V2_NAME.fullmatch(selected.name)[1] == approved.digest
    assert (selected / "bin/python").resolve(strict=True) == PYTHONS[-1]
    sealed = _snapshot(selected)
    second = _advance(first, B)
    _platform(stage, B, selected).prepare(first, second, ("agent", "console"))
    manager = Coordinator(host.ROOT, _platform())
    atomic_json(manager.previous, manifest(first))
    atomic_json(manager.registry, manifest(second))
    atomic_json(manager.journal, dict(old=manifest(first), new=manifest(second), phase="complete",
                                      scope="shared", epoch=2, independent_ok=True))
    _installed(B, selected)

    # A different SHA can reuse this exact build, even after the offline media
    # are removed. The independent site and legacy launcher are still on A.
    approved.folder.rename(tmp_path / "offline")
    (stage / "agent/feishu/module.py").write_text("VER = 2\n")
    assert _prepare(stage, C, scope="agent", report=_report(_SAME, _SAME, _SAME)) == selected
    split = _advance(second, C, ("agent",))
    updating = _platform(stage, C, selected)
    updating.prepare(second, split, ("agent",))
    assert split["agent"].sha == C and split["console"].sha == B
    assert _snapshot(selected) == sealed and _snapshot(old) == before
    atomic_json(manager.previous, manifest(second))
    atomic_json(manager.registry, manifest(split))
    manager.platform = updating
    updating.verify_live = updating.verify_route = updating.assert_inactive = Mock()
    manager.record = dict(old=manifest(second), new=manifest(split), phase="complete",
                          scope="agent", epoch=3, independent_ok=True)
    atomic_json(manager.journal, manager.record)
    manager.status = {}
    manager._inspect = lambda t, *a, **kw: manager.status.update(
        {t.address: dict(evidence=dict(channel_modes=3), blockers={})})
    assert retirement._guard(manager) == (split, second)
    for sha, path in ((A, old), (B, selected), (C, selected)):
        assert refs._release_venv(tmp_path, host.RELEASES / sha) == path
        _installed(sha, path)

    reader = _platform()
    reader.verify_recovery(second, split)
    assert not reader._migration.called and not reader.start.called
    reader.prepare(split, _advance(split, B, ("agent",)), ("agent",))
    assert reader.python == selected / "bin/python"
    reader.prepare(second, _advance(second, A), ("agent", "console"))
    assert reader.python == old / "bin/python" and reader._migration.call_count == 4
    assert [item.kwargs.get("selected") for item in reader._migration.call_args_list] == [
        None, (host.RELEASES / C, selected / "bin/python"),
        None, (host.RELEASES / B, selected / "bin/python"),
    ]
    assert _snapshot(old) == before and _snapshot(selected) == sealed
    assert [(p.lstat().st_ino, p.readlink()) for p in links] == link_ids
    assert (host.RELEASES / A / "release.json").read_bytes() == original_meta
    _check_candidate_against_split(stage, old, selected)
    assert retirement._guard(manager) == (split, second)
    assert _snapshot(old) == before and _snapshot(selected) == sealed
    (selected / runtime.READY).unlink()
    failed = _platform()
    with pytest.raises(ReleaseBlocked):
        failed.prepare(first, second, ("agent", "console"))
    with pytest.raises(ReleaseBlocked):
        retirement._guard(manager)
    assert not failed._migration.called and not failed.start.called
    assert _snapshot(old) == before and not (selected / runtime.READY).exists()


@pytest.mark.parametrize("fault", ["writable", "hardlink", "missing"])
def test_installed_launcher_never_imports_untrusted_sibling(tmp_path, monkeypatch, fault):
    from tests.test_slot_runtime_builds import _readers

    stage, old, _ = _base(tmp_path)
    control = _readers(tmp_path)
    atomic_json(stage / "release.json", dict(venv=str(old), shared="a" * 64))
    monkeypatch.setattr(host, "HOME", tmp_path)
    monkeypatch.setattr(host, "ROOT", control)
    relative = stage.relative_to(tmp_path / ".boyi-deploy")
    monkeypatch.setattr(host, "RELEASES", tmp_path / ".boyi-deploy")
    helper = control / "sqlite_runtime.py"
    if fault == "writable":
        helper.chmod(0o666)
    if fault == "hardlink":
        os.link(helper, tmp_path / "alias")
    if fault == "missing":
        helper.unlink()
    before = _snapshot(tmp_path)
    with pytest.raises(subprocess.CalledProcessError):
        _installed(relative, old)
    assert _snapshot(tmp_path) == before


def test_healthy_slot_cannot_authorize_a_different_management_interpreter(tmp_path):
    from tests.test_slot_runtime_builds import _readers

    stage, old, _ = _base(tmp_path)
    control = _readers(tmp_path)
    atomic_json(stage / "release.json", dict(venv=str(old), shared="a" * 64))
    before = _snapshot(tmp_path)
    for interpreter, ok in ((old / "bin/python", True), (PYTHONS[0], False)):
        result = subprocess.run([interpreter, "-I", "-B", "-c", _LAUNCH, control, stage, old],
                                cwd="/", timeout=20, capture_output=True)
        assert (result.returncode == 0) is ok
    assert _snapshot(tmp_path) == before


def _check_candidate_against_split(stage, old, selected):
    # A is still the original site. The live C/B pair uses A+X, not the original locks.
    candidate = stage.with_name("release-next")
    shutil.copytree(stage, candidate, ignore=shutil.ignore_patterns("_infrastructure"))
    lock = candidate / "agent/requirements.lock"
    sha = "d" * 40
    lock.write_text("agent==2\nextra==1\n")
    version = ("changed", 0, 0, 1)
    before = _snapshot(old.parent)
    _prepare(candidate, sha, error="agent_dependencies_not_additive", report=_report(version, _SAME, version))
    assert before == _snapshot(old.parent)

    # Returning to the exact original lock is read-only even though X disappears.
    lock.write_text("agent==1\n")
    (candidate / runtime.POLICY).write_bytes(_encoded(dict(protocol=1)))
    removal = ("changed", 0, 1, 0)
    assert _prepare(candidate, sha, report=_report(removal, _SAME, removal)) == old
    assert before == _snapshot(old.parent)

    # A+Y remains strictly additive relative to A. Losing X is visible, not a new veto.
    lock.write_text("agent==1\nreplacement==1\n")
    _artifacts(host.HOME, candidate, PYTHONS[-1])
    swap = ("changed", 1, 1, 0)
    new = _prepare(candidate, sha, report=_report(swap, _SAME, swap))
    assert new not in (old, selected) and (new / runtime.READY).is_file()
