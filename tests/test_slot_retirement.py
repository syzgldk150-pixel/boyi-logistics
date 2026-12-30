"""Retirement is an optional post-commit action, never an activation retry."""
from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
import shutil
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.slots import cli, host, retirement, runtime_identity as runtime
from deploy.slots.coordinator import Coordinator, atomic_json, read_json
from shared.release_slot import ReleaseBlocked

LIVE, LAST, OLD, OTHER = (ch * 40 for ch in "abcd")


def _pair(agent, console, slot, epoch):
    return {s: dict(service=s, slot=slot, sha=sha, epoch=epoch)
            for s, sha in (("agent", agent), ("console", console))}


def _tree(env, sha, *, capable=True):
    stage = env.root.parent / ("release-" + sha[:12] + "-20261219000000")
    stage.mkdir(mode=0o700)
    (stage / "_manifests").mkdir()
    for scope, names in {
        "console": ("requirements.lock", "static/style.css", "static/console_ui.js", "services/release.py"),
        "agent": ("requirements.lock", "agent/tms_runtime/tasks.py", "feishu/gateway.py"),
        "shared": ("module.py",)
    }.items():
        for name in names:
            path = stage / scope / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("STATIC_ARCHIVE_PROTOCOL = 1\n" if capable and name == "services/release.py" else name)
        (stage / f"_manifests/{scope}.txt").write_text("".join(name + "\n" for name in names))
    release = host.materialize(stage, sha, env.venv)
    (stage / "_rollback").mkdir(mode=0o700)
    atomic_json(stage / "_rollback/slot-manifest.json", env.manager.record["old"])
    return release, stage


@pytest.fixture
def env(tmp_path, monkeypatch):
    for relative in retirement._LINKS:
        (tmp_path / relative).mkdir(mode=0o700, parents=True)
    root = tmp_path / ".boyi-deploy/v3"
    root.mkdir(parents=True, mode=0o700)
    (root / "console-grants").mkdir(mode=0o700)
    key = runtime.joint_digest(dict.fromkeys(runtime.LOCKS, hashlib.sha256(b"requirements.lock").hexdigest()))
    venv = tmp_path / ".boyi-venvs" / ("runtime-deps-" + key)
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").touch(mode=0o700)
    (venv / runtime.LEGACY_MARKER).write_text(key + "\n")
    monkeypatch.setattr(host, "HOME", tmp_path)
    monkeypatch.setattr(host, "RELEASES", tmp_path / "releases")
    monkeypatch.setattr(retirement, "collect_references", lambda home: set())
    platform = Mock(sha=LIVE, assert_inactive=Mock())
    manager = Coordinator(root, platform)
    manager.status = {}
    def inspect(target, *args, **kwargs):
        manager.status.setdefault(target.address, dict(blockers={}, evidence={"channel_modes": 3}))
    manager._inspect = Mock(side_effect=inspect)
    old = _pair(LAST, OTHER, "A", 2)
    new = _pair(LIVE, LIVE, "B", 3)
    manager.record = dict(old=old, new=new, phase="complete", scope="shared", epoch=3, independent_ok=True)
    atomic_json(manager.journal, manager.record)
    atomic_json(manager.previous, old)
    atomic_json(manager.registry, new)
    e = SimpleNamespace(home=tmp_path, manager=manager, root=root, venv=venv,
                        archive=tmp_path / "static-archive" / OLD)
    e.live, platform.stage = _tree(e, LIVE)
    e.last, _ = _tree(e, LAST)
    e.other, _ = _tree(e, OTHER)
    e.old, e.stage = _tree(e, OLD)
    e.marker = root / "console-grants" / ("served-" + OLD)
    e.marker.touch(mode=0o600)
    return e


def test_archive_before_removing_only_unused_release_and_keep_logs(env):
    logs = env.old / "agent/logs"
    logs.mkdir()
    (logs / "preserved.log").write_text("fixture")
    for link in retirement._LINKS:
        (env.home / link / "untouched").touch()
    assert retirement.retire(env.manager, dry_run=True)["releases"] == 1
    assert env.old.exists() and not env.archive.exists()
    assert not (env.manager.platform.stage / retirement._RECEIPT).exists()
    result = retirement.retire(env.manager)
    assert result["releases"] == result["archived"] == 1
    assert not env.old.exists() and (env.archive / "static/style.css").is_file()
    assert len(list((env.root / "retired-logs").glob("*/preserved.log"))) == 1
    assert all((env.home / link / "untouched").exists() for link in retirement._LINKS)
    assert all(x.is_dir() for x in (env.live, env.last, env.other, env.venv, env.stage))
    assert retirement.retire(env.manager)["releases"] == 0
    assert read_json(env.manager.previous) == env.manager.record["old"]


def test_failed_removal_cannot_age_the_archive_early(env, monkeypatch):
    from deploy.slots import static_archive

    static_archive.archive_static(env.home, OLD)
    metadata = env.archive / "archive.json"
    when = read_json(metadata)["retired_ns"] + 8 * 86400 * 10**9
    monkeypatch.setattr(static_archive.time, "time_ns", lambda: when)
    assert retirement.retire(env.manager)["archived"] == 1
    assert read_json(metadata)["retired_ns"] == when


def test_partial_publish_and_legacy_gateway_references(env, monkeypatch):
    current = _pair(LIVE, OTHER, "B", 3)
    current["console"] = env.manager.record["old"]["console"]
    env.manager.record.update(new=current, scope="agent")
    atomic_json(env.manager.journal, env.manager.record)
    atomic_json(env.manager.registry, current)
    monkeypatch.setattr(retirement, "collect_references", lambda home: {env.old, env.venv})
    assert retirement.retire(env.manager)["releases"] == 0
    assert all(x.is_dir() for x in (env.live, env.last, env.old, env.other))


@pytest.mark.parametrize("case", ["previous", "live", "journal", "rollback", "route", "owner", "new_ref", "channel"])
def test_ambiguous_state_does_not_delete(env, monkeypatch, case):
    manager = env.manager
    if case == "previous":
        manager.previous.unlink()
    if case == "live":
        atomic_json(manager.registry, manager.record["old"])
    if case == "journal":
        atomic_json(manager.journal, dict(manager.record, phase="draining"))
    if case == "rollback":
        atomic_json(manager.platform.stage / "_rollback/slot-manifest.json", manager.record["new"])
    if case == "route":
        manager.platform.verify_route.side_effect = ReleaseBlocked()
    if case == "owner":
        manager._inspect.side_effect = ReleaseBlocked()
    if case == "channel":
        agent = manager.current()["agent"]
        manager._inspect(agent)
        manager.status[agent.address]["blockers"]["feishu_inbox_unverified"] = 1
    if case == "new_ref":
        monkeypatch.setattr(retirement, "collect_references", Mock(side_effect=[set(), {env.old}]))
    with pytest.raises((ReleaseBlocked, FileNotFoundError)):
        retirement.retire(manager)
    assert all(x.is_dir() for x in (env.old, env.last, env.live, env.other, env.stage))


@pytest.mark.parametrize("case", ["link", "extra", "state", "hardlink", "tamper", "untrusted", "archive"])
def test_unmanaged_or_damaged_tree_is_kept(env, case):
    path = env.old / "shared/module.py"
    if case == "link":
        (env.old / "agent/logs").symlink_to(env.home)
    if case == "extra":
        (env.old / "unowned.data").touch()
    if case == "state":
        link = env.old / retirement._LINKS[0]
        link.unlink()
        link.symlink_to(env.home)
    if case == "hardlink":
        os.link(path, env.home / "hardlink")
    if case == "tamper":
        path.write_text("changed")
    if case == "untrusted":
        path.chmod(0o666)
    if case == "archive":
        env.archive.parent.mkdir(mode=0o700)
        env.archive.mkdir(mode=0o700)
    result = retirement.retire(env.manager)
    assert result["releases"] == 0 and result["retained"] >= 1
    assert env.old.is_dir() and path.is_file()


@pytest.mark.parametrize("stage", [False, True], ids=["code", "stage"])
@pytest.mark.parametrize("when", ["final_census", "quarantined"])
@pytest.mark.parametrize("change", ["replacement", "extra", "code", "link", "metadata", "hardlink"])
def test_retirement_rechecks_the_original_tree_before_removal(env, monkeypatch, stage, when, change):
    target = env.stage if stage else env.old
    if stage:
        atomic_json(target / retirement._RECEIPT, retirement._receipt(target, OLD, read_json(env.old / "release.json")))
        os.utime(target / retirement._RECEIPT, (1, 1))
        env.old.rename(env.home / "retired-code")
    else:
        (target / "agent/logs").mkdir()
        (target / "agent/logs/keep").write_text("fixture")
    external = env.home / "outside"
    external.write_text("untouched")
    original = env.home / "original"
    changed = []
    rename, remove = Path.rename, shutil.rmtree

    def mutate(path):
        changed.append(path)
        if change == "replacement":
            rename(path, original)
            shutil.copytree(original, path, symlinks=True)
            assert not path.samefile(original)
        elif change == "extra":
            (path / "shared/late.note").touch()
        elif change == "code":
            (path / "shared/module.py").write_text("changed")
        elif change == "link":
            link = path / ("shared/module.py" if stage else retirement._LINKS[0])
            link.unlink()
            link.symlink_to(external)
        elif change == "hardlink":
            os.link(path / "shared/module.py", env.home / "other")
        elif stage:
            atomic_json(path / "_rollback/slot-manifest.json", env.manager.record["new"])
        else:
            metadata = path / "release.json"
            atomic_json(metadata, dict(read_json(metadata), venv=str(env.home / "unexpected")))

    def observe(path):
        if census.call_count == 2 and when == "final_census":
            mutate(target)
        return set()

    def on_rename(path, dest):
        result = rename(path, dest)
        if path == target and when == "quarantined":
            mutate(result)
        return result

    def guard(path, *args, **kwargs):
        assert Path(path).name != target.name, "unverified tree reached deletion"
        return remove(path, *args, **kwargs)

    guard.avoids_symlink_attacks = remove.avoids_symlink_attacks
    census = Mock(side_effect=observe)
    monkeypatch.setattr(retirement, "collect_references", census)
    monkeypatch.setattr(Path, "rename", on_rename)
    monkeypatch.setattr(shutil, "rmtree", guard)
    with pytest.raises(ReleaseBlocked, match="retirement_unverified"):
        retirement.retire(env.manager)
    assert len(changed) == 1 and changed[0].is_dir() and external.read_text() == "untouched"
    assert (changed[0] == target) == (when == "final_census")
    if when == "quarantined":
        assert changed[0].parent.parent == env.root and changed[0].parent.name.startswith(".retiring-")
    if change == "replacement":
        assert original.is_dir()
    if not stage:
        assert (changed[0] / "agent/logs/keep").read_text() == "fixture"
    assert read_json(env.manager.journal) == env.manager.record
    assert all(p.is_dir() for p in (env.live, env.last, env.other, env.venv))
    env.manager.platform.start.assert_not_called()


@pytest.mark.parametrize("when", ["census", "quarantined", "logs"])
def test_late_change_defers_cleanup_without_removing_logs_or_reporting_a_retry(env, monkeypatch, when, capsys):
    logs = env.old / "agent/logs"
    logs.mkdir()
    (logs / "preserved.log").write_text("original")
    manager = env.manager
    rename = Path.rename
    calls = []

    def references(home):
        calls.append(home)
        if len(calls) == 2 and when == "census":
            atomic_json(manager.previous, _pair(OLD, OLD, "A", 2))
        return set()

    def move(path, dest):
        result = rename(path, dest)
        if path == env.old and when == "quarantined":
            atomic_json(manager.previous, _pair(OLD, OLD, "A", 2))
        if path.name == "logs" and when == "logs":
            path.mkdir()
            (path / "new.log").write_text("late")
        return result

    monkeypatch.setattr(retirement, "collect_references", references)
    monkeypatch.setattr(Path, "rename", move)
    cli._cleanup(manager)
    assert capsys.readouterr().out == "slot_cleanup=deferred reason=retirement_unverified\n"
    assert read_json(manager.journal) == manager.record
    assert read_json(manager.registry) == manager.record["new"]
    manager.platform.start.assert_not_called()
    manager.platform.route.assert_not_called()
    if when == "census":
        assert (logs / "preserved.log").read_text() == "original"
        assert not list(env.root.glob(".retiring-*"))
    else:
        retired, = env.root.glob(".retiring-*/" + OLD)
        assert (retired / "shared/module.py").is_file()
        if when == "logs":
            assert (retired / "agent/logs/new.log").read_text() == "late"
            saved, = (env.root / "retired-logs").glob("*/preserved.log")
            assert saved.read_text() == "original"
        else:
            assert (retired / "agent/logs/preserved.log").read_text() == "original"


def test_legacy_rollback_console_must_still_serve_its_pages(env):
    version, _ = _tree(env, "e" * 40, capable=False)
    old = _pair(LAST, version.name, "A", 2)
    env.manager.record.update(old=old)
    atomic_json(env.manager.journal, env.manager.record)
    atomic_json(env.manager.previous, old)
    atomic_json(env.manager.platform.stage / "_rollback/slot-manifest.json", old)
    retirement.retire(env.manager)
    assert env.old.is_dir() and not env.archive.exists()
    env.marker.unlink()
    retirement.retire(env.manager)
    assert not env.old.exists() and version.exists()


@pytest.mark.parametrize("case", [
    "verified", "fresh", "backup", "incomplete", "reference", "drift", "other_python", "orphan_cache",
])
def test_only_aged_successful_stages_with_matching_receipt(env, monkeypatch, case):
    receipt = env.stage / retirement._RECEIPT
    if case != "incomplete":
        atomic_json(receipt, retirement._receipt(env.stage, OLD, read_json(env.old / "release.json")))
        if case != "fresh":
            os.utime(receipt, (1, 1))
    cache = env.stage / "shared/__pycache__"
    cache.mkdir()
    filename = {"other_python": "module.cpython-314.pyc", "orphan_cache": "unknown.cpython-310.pyc"}.get(
        case, "module.cpython-310.pyc")
    (cache / filename).touch()
    if case == "backup":
        (env.stage / "_rollback/backup").touch()
    if case == "reference":
        monkeypatch.setattr(retirement, "collect_references", lambda home: {env.stage})
    if case == "drift":
        atomic_json(env.stage / "_rollback/slot-manifest.json", env.manager.record["new"])
    assert retirement.retire(env.manager)["stages"] == int(case == "verified")
    assert env.stage.exists() == (case != "verified")
    if case in {"other_python", "orphan_cache"}:
        assert (cache / filename).is_file()


@pytest.mark.parametrize("mode", ["ordinary", "emergency", "failed", "lost_ack", "resolve", "low_memory", "rollback", "postcheck"])
def test_cli_cleanup_is_not_a_second_transaction(env, monkeypatch, mode, capsys):
    manager = env.manager
    monkeypatch.setattr(cli, "ROOT", env.root)
    manager.timings = {}
    manager.platform.minimum_mib = None
    manager.platform.memory_stats = {}
    manager.platform.watch_memory.return_value = nullcontext()
    manager.platform.low_memory.is_set.return_value = mode == "low_memory"
    manager.record["independent_ok"] = mode != "postcheck"
    atomic_json(manager.journal, manager.record)
    manager.run = Mock(return_value=manager.record)
    manager.resolve = Mock(return_value=dict(manager.record))
    sweep = Mock(side_effect=OSError("private exception detail"))
    monkeypatch.setattr(retirement, "retire", sweep)
    args = SimpleNamespace(operation=mode if mode in ("resolve", "rollback") else "publish",
                           sha=LIVE, scope="shared", emergency="1" if mode == "emergency" else "0")
    if mode in ("failed", "lost_ack"):
        manager.record["phase"] = "activating" if mode == "lost_ack" else "preparing"
        manager.run.side_effect = ReleaseBlocked()
    if mode == "failed":
        with pytest.raises(ReleaseBlocked):
            cli.execute(args, manager)
    else:
        cli.execute(args, manager)
    output = capsys.readouterr().out
    assert sweep.call_count == int(mode in ("ordinary", "emergency"))
    assert manager.run.call_count == int(mode != "resolve")
    if mode == "postcheck":
        assert "slot_transaction=complete" in output and "slot_independent=unverified" in output
        assert not manager.resolve.called and "slot_registry=" in output
    if sweep.called:
        assert "slot_transaction=complete" in output and "slot_cleanup=deferred" in output
        assert "private exception" not in output


@pytest.mark.parametrize("case", ["release", "nested", "archive", "missing", "malformed", "sibling"])
def test_same_filesystem_bind_mount_or_missing_evidence_never_deleted(env, case, monkeypatch):
    from io import BytesIO
    from pathlib import Path
    from deploy.slots import static_archive

    base = b"10 9 0:1 / / rw - ext4 /dev/test rw\n"
    if case == "archive":
        static_archive.archive_static(env.home, OLD)
        env.old.rename(env.home / "elsewhere")
        data = read_json(env.archive / "archive.json")
        monkeypatch.setattr(static_archive.time, "time_ns", lambda: data["retired_ns"] + 8 * 86400 * 10**9)
        mount = env.archive / "static"
    else:
        mount = {"release": env.old, "sibling": env.home / "releases" / (OLD + "x")}.get(
            case, env.old / "shared/bind path")
    path = os.fsencode(mount).replace(b" ", b"\\040")
    table = base + b"11 10 0:1 /src " + path + b" rw - ext4 /dev/test rw\n"
    original = Path.open

    def opener(self, *args, **kwargs):
        if str(self) != "/proc/self/mountinfo":
            return original(self, *args, **kwargs)
        if case == "missing":
            raise PermissionError()
        return BytesIO(b"invalid\n" if case == "malformed" else table)

    monkeypatch.setattr(Path, "open", opener)
    if case == "archive":
        with pytest.raises(ReleaseBlocked):
            static_archive.prune_static(env.home, set())
        assert (env.archive / "static/style.css").exists()
    else:
        result = retirement.retire(env.manager)
        assert result["releases"] == int(case == "sibling")
        assert env.old.exists() == (case != "sibling")


@pytest.mark.parametrize("reason", ["marker", "previous", "postcheck"])
def test_unverified_standby_or_independent_service_defers_the_entire_cleanup(env, reason):
    if reason == "marker":
        (env.venv / runtime.LEGACY_MARKER).unlink()
    elif reason == "previous":
        metadata = read_json(env.last / "release.json")
        atomic_json(env.last / "release.json", metadata | {"runtime": {"protocol": 2}})
    else:
        env.manager.record["independent_ok"] = False
        atomic_json(env.manager.journal, env.manager.record)
    with pytest.raises(ReleaseBlocked, match="retirement_unverified"):
        retirement.retire(env.manager)
    assert env.old.is_dir() and env.venv.is_dir()
    assert not (env.manager.platform.stage / retirement._RECEIPT).exists()
