"""Read both generations through the same immutable binding, never by directory order."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import hashlib
import json
import os
import shutil
import sys

import pytest

from deploy.slots import host, launch
from shared.release_slot import ReleaseBlocked
from tests.test_slot_sqlite_runtime import PYTHONS, _locks, _snapshot, _venv


def _release(home, sha, venv):
    tree = home / "releases" / sha
    tree.mkdir(mode=0o700, parents=True)
    for name in ("agent", "console"):
        target = tree / name / "requirements.lock"
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(home / name / "requirements.lock", target)
    path = tree / "release.json"
    path.write_text(json.dumps({"venv": str(venv), "shared": "f" * 64}))
    path.chmod(0o600)
    return tree


@pytest.mark.parametrize("failure", ["none", "marker", "marker_alias", "lock", "path", "broken_python", "unexpected_record"])
def test_installed_reader_validates_legacy_binding_before_exec(tmp_path, monkeypatch, failure):
    locks = _locks(tmp_path, (tmp_path, tmp_path))
    venv, _ = _venv(tmp_path, locks, PYTHONS[0])
    sha = "a" * 40
    tree = _release(tmp_path, sha, venv)
    control = tmp_path / ".boyi-deploy/v3"
    control.mkdir(parents=True, mode=0o700)
    registry = control / "current.json"
    registry.write_text(json.dumps({s: {"sha": sha, "service": s} for s in ("agent", "console")}))
    registry.chmod(0o600)
    marker = venv / ".boyi-requirements.sha256"
    if failure == "marker":
        marker.unlink()
    elif failure == "marker_alias":
        os.link(marker, tmp_path / "alias")
    elif failure == "lock":
        (tree / "console/requirements.lock").write_text("wrong==2\n")
    elif failure == "path":
        alternate = venv.rename(venv.parent / "unmanaged")
        (tree / "release.json").write_text(json.dumps({"venv": str(alternate)}))
    elif failure == "broken_python":
        (venv / "bin/python").unlink()
    elif failure == "unexpected_record":
        (tree / "release.json").write_text(json.dumps({"venv": str(venv), "runtime": {"protocol": 99}}))

    for service in ("agent", "console"):
        (tmp_path / service / ".venv").symlink_to(venv)
    monkeypatch.setattr(launch, "sys", SimpleNamespace(prefix=venv, executable=venv / "bin/python",
                                                      version_info=sys.version_info))
    monkeypatch.setattr(launch, "HOME", tmp_path)
    monkeypatch.setattr(launch, "ROOT", control)
    monkeypatch.chdir(tmp_path)
    execute = Mock(side_effect=SystemExit(0))
    monkeypatch.setattr(launch.os, "execve", execute)
    before = _snapshot(tmp_path)
    if failure == "none":
        with pytest.raises(SystemExit):
            launch.launch("manage", "rollback")
        execute.assert_called_once()
        assert execute.call_args.args[0] == str(venv / "bin/python")
    else:
        with pytest.raises(RuntimeError, match="runtime"):
            launch.launch("manage", "rollback")
        execute.assert_not_called()
    assert before == _snapshot(tmp_path)


def test_exact_legacy_joint_digest_and_unmodified_reuse(tmp_path):
    from deploy.slots import runtime_identity as runtime

    locks = _locks(tmp_path, (tmp_path, tmp_path))
    old, _ = _venv(tmp_path, locks, PYTHONS[0])
    expected = hashlib.sha256(
        f"agent={locks['agent/requirements.lock']}\nconsole={locks['console/requirements.lock']}\n".encode()
    ).hexdigest()
    before = _snapshot(tmp_path)
    assert runtime.joint_digest(dict(reversed(list(locks.items())))) == expected
    assert runtime.environment(tmp_path, locks, candidate=old) == old
    assert _snapshot(tmp_path) == before


def test_unavailable_current_runtime_refuses_before_materializing_new_tree(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "HOME", tmp_path)
    monkeypatch.setattr(host, "ROOT", tmp_path)
    monkeypatch.setattr(host, "RELEASES", tmp_path / "releases")
    locks = _locks(tmp_path, (tmp_path, tmp_path))
    old, _ = _venv(tmp_path, locks, PYTHONS[0])
    tree = _release(tmp_path, "a" * 40, old)
    slots = {key: SimpleNamespace(sha=tree.name) for key in ("agent", "console")}
    (old / ".boyi-requirements.sha256").unlink()
    monkeypatch.setattr(host, "verify_tree", lambda t: json.loads((tree / "release.json").read_bytes()))
    store = Mock(side_effect=AssertionError("unverified incumbent reached materialization"))
    monkeypatch.setattr(host, "materialize", store)
    platform = host.Host(tmp_path / "stage", "b" * 40, old)
    before = _snapshot(tmp_path)
    with pytest.raises(ReleaseBlocked, match="sqlite_|runtime_"):
        platform.prepare(slots, slots, ("agent", "console"))
    store.assert_not_called()
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("issue", ["unready", "alias", "shared_policy", "runtime_meta"])
def test_untrusted_bindings_are_refused_before_writing_or_probing(tmp_path, monkeypatch, issue):
    monkeypatch.setattr(host, "HOME", tmp_path)
    monkeypatch.setattr(host, "RELEASES", tmp_path / "releases")
    stage = tmp_path / "stage"
    locks = _locks(tmp_path, (stage, stage))
    old, _ = _venv(tmp_path, locks, PYTHONS[0])
    (stage / "_manifests").mkdir()
    for name in ("agent", "console", "shared"):
        (stage / "_manifests" / f"{name}.txt").write_text("" if name == "shared" else "requirements.lock\n")
    if issue in ("unready", "alias"):
        (tmp_path / "alias").symlink_to(old)
        if issue == "unready":
            (old / ".boyi-requirements.sha256").unlink()
        (tmp_path / "agent/agent/tms_runtime").mkdir(parents=True)
        (tmp_path / "agent/feishu").mkdir()
        before = _snapshot(tmp_path)
        with pytest.raises(ReleaseBlocked):
            host.materialize(stage, "a" * 40, old if issue == "unready" else tmp_path / "alias")
    else:
        targets = {name: SimpleNamespace(sha=char * 40, service=name)
                   for char, name in zip("ab", ("agent", "console"), strict=True)}
        _locks(tmp_path, (tmp_path, tmp_path))
        for name, target in targets.items():
            tree = _release(tmp_path, target.sha, old)
            meta = json.loads((tree / "release.json").read_bytes())
            tag = target.sha[0] if issue == "shared_policy" else "f"
            meta["fingerprints"] = {"shared": tag * 64}
            if issue == "runtime_meta" and name == "console":
                meta["runtime"] = {"protocol": 2}
            (tree / "release.json").write_text(json.dumps(meta))
        monkeypatch.setattr(host, "verify_tree",
                            lambda t: json.loads((host.RELEASES / t.sha / "release.json").read_bytes()))
        probe = Mock(side_effect=AssertionError("invalid binding reached the interpreter"))
        monkeypatch.setattr(host, "check_sqlite", probe)
        before = _snapshot(tmp_path)
        with pytest.raises(ReleaseBlocked):
            host.Host(None, None, None).select_runtime(targets)
        assert not probe.called
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("case", ["other_lock", "selected_lock", "shared", "different_runtime", "candidate"])
def test_launcher_uses_exact_pair_for_split_sha_and_preparing_candidate(tmp_path, monkeypatch, case):
    from deploy.slots.coordinator import atomic_json

    locks = _locks(tmp_path, (tmp_path, tmp_path))
    venv, _ = _venv(tmp_path, locks, PYTHONS[0])
    for name in ("agent", "console"):
        (tmp_path / name / ".venv").symlink_to(venv)
    left, right = [_release(tmp_path, ch * 40, venv) for ch in "ab"]
    control = tmp_path / ".boyi-deploy/v3"
    control.mkdir(mode=0o700, parents=True)
    current = {s: dict(service=s, slot="A", epoch=1, sha=tree.name)
               for s, tree in (("agent", left), ("console", right))}
    atomic_json(control / "current.json", current)
    if case in ("other_lock", "selected_lock"):
        ((left if case == "other_lock" else right) / "console/requirements.lock").write_text("not-selected==1\n")
    elif case == "candidate":
        incoming = _release(tmp_path, "c" * 40, venv)
        (incoming / "agent/requirements.lock").write_text("wrong==1\n")
        candidate = dict(current["agent"], slot="B", sha=incoming.name, epoch=2)
        atomic_json(control / "agent-B.json", candidate)
        atomic_json(control / "handover.json", dict(phase="preparing", old=current, new=dict(current, agent=candidate)))
    else:
        meta = json.loads((right / "release.json").read_bytes())
        if case == "shared":
            meta["shared"] = "b" * 64
        else:
            meta["venv"] = str(tmp_path / "unrelated")
        atomic_json(right / "release.json", meta)
    monkeypatch.setattr(launch, "sys", SimpleNamespace(prefix=venv, executable=venv / "bin/python",
                                                      version_info=sys.version_info))
    monkeypatch.setattr(launch, "HOME", tmp_path)
    monkeypatch.setattr(launch, "ROOT", control)
    monkeypatch.chdir(tmp_path)
    execute = Mock(side_effect=SystemExit(0))
    monkeypatch.setattr(launch.os, "execve", execute)
    before = _snapshot(tmp_path)
    if case == "other_lock":
        with pytest.raises(SystemExit):
            launch.launch("manage", "rollback")
        execute.assert_called_once()
    else:
        with pytest.raises(RuntimeError, match="invalid runtime"):
            if case == "candidate":
                launch.launch("agent", "B")
            else:
                launch.launch("manage", "rollback")
        execute.assert_not_called()
    assert _snapshot(tmp_path) == before
