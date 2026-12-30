"""Offline census of restart and runtime dependencies. Never inspect the real host."""
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from deploy.slots import release_references as refs
from deploy.slots.coordinator import atomic_json
from shared.release_slot import ReleaseBlocked


def _env(home, ch):
    root = home / ".boyi-venvs" / ("runtime-deps-" + ch * 64)
    (root / "bin").mkdir(parents=True)
    (root / "bin/python").touch()
    return root


def _release(home, ch):
    directory = home / "releases" / (ch * 40)
    directory.mkdir(mode=0o700, parents=True)
    (directory / "agent").mkdir()
    (directory / "console").mkdir()
    atomic_json(directory / "release.json", {"venv": str(_env(home, ch))})
    return directory


def _legacy_release(home, ch):
    from tests.test_slot_sqlite_runtime import _venv

    tree = home / "releases" / (ch * 40)
    tree.mkdir(mode=0o700, parents=True)
    for name in refs.runtime.LOCKS:
        lock = tree / name
        lock.parent.mkdir()
        lock.write_text(f"{lock.parent.name}==1\n# {ch}\n")
    locks = refs.runtime.lock_digests(tree, tree, home=home)
    python = home.parent / "proc/python"
    python.parent.mkdir(exist_ok=True)
    python.touch(mode=0o700)
    venv, _ = _venv(home, locks, python)
    atomic_json(tree / "release.json", {"venv": str(venv)})
    return tree, venv


def _gateway_runtime(c, unit, venv):
    if unit["MainPID"] != "0":
        process = c.proc / unit["MainPID"]
        (process / "exe").unlink()
        (process / "exe").symlink_to((venv / "bin/python").resolve(strict=True))
        (process / "maps").write_text(f"0-1 r-xp 00000000 08:00 1 {venv}/lib/module.so\n")


def _legacy_unit(c, kind, tree, venv):
    # Reproduce the historical installer, independently of the production validator.
    template = Path(__file__).resolve().parents[1] / f"agent/deploy/{kind}-gateway.service.example"
    body = "# Offline template only. Replace both reviewed placeholders before installation.\n"
    body += template.read_text().split("\n", 1)[1].replace(f"/gateways/{kind}/", "/releases/")
    body = body.replace("/home/boyce", str(c.home)).replace("@SHA@", tree.name).replace("@VENV@", venv.name)
    unit = c.units[f"boyi-{kind}-gateway"]
    unit["WorkingDirectory"] = str(tree / "agent")
    Path(unit["FragmentPath"]).write_text(body)
    _gateway_runtime(c, unit, venv)
    return unit


def _process(proc, pid, cwd):
    process = proc / str(pid)
    (process / "fd").mkdir(parents=True)
    (process / "stat").write_text(f"{pid} (a ) process) S " + "0 " * 18 + "12345\n")
    (process / "cwd").symlink_to(cwd)
    (process / "exe").symlink_to(proc / "python")
    (process / "maps").touch()
    return process


@pytest.fixture
def census(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    proc = tmp_path / "proc"
    monkeypatch.setattr(refs, "_PROC", proc)
    systemd = tmp_path / "systemd"
    systemd.mkdir()
    monkeypatch.setattr(refs, "_UNIT_DIR", systemd)
    monkeypatch.setattr(refs, "_UNIT_UID", os.geteuid())
    stable = _env(home, "0")
    for role in ("agent", "console"):
        (home / role).mkdir()
        (home / role / ".venv").symlink_to(stable)
    live = _release(home, "a")
    old, old_venv = _legacy_release(home, "b")
    _process(proc, os.getpid(), home)
    units = {}
    for name, role in refs._SERVICES.items():
        receiver = role in ("wechat", "feishu")
        working = old / "agent" if receiver else home / role
        running = name in ("agent", "console-green", "boyi-feishu-gateway", "receipt-share")
        pid = os.getpid() + len(units) + 100 if running else 0
        if running:
            cwd = {"agent": live / "agent", "console-green": live}.get(name, working)
            _process(proc, pid, cwd)
        units[name] = dict(Id=name + ".service", User="boyce", LoadState="loaded",
                           ActiveState="active" if running else "inactive", NeedDaemonReload="no",
                           MainPID=str(pid), ControlPID="0", WorkingDirectory=str(working),
                           FragmentPath=str(systemd / (name + ".service")), DropInPaths="")

    def show(*args, timeout):
        assert args[:3] == ("systemctl", "show", "--no-pager") and 0 < timeout <= 10
        assert args[3] == "--all" and args[4].startswith("--property=")
        assert set(args[4].split("=")[1].split(",")) == {
            "Id", "User", "LoadState", "ActiveState", "NeedDaemonReload",
            "MainPID", "ControlPID", "WorkingDirectory", "FragmentPath", "DropInPaths",
        }
        assert set(args[5:]) == {
            "agent.service", "agent-green.service", "console.service", "console-green.service",
            "boyi-feishu-gateway.service", "boyi-wechat-gateway.service", "receipt-share.service",
            "boyi-history-retention.service",
        }
        return "\n\n".join("\n".join(f"{k}={v}" for k, v in fields.items()) for fields in units.values())

    monkeypatch.setattr(refs, "run", show)
    bundles = {}
    monkeypatch.setattr(refs, "verify_bundle", lambda path, *, home: bundles[path])
    c = SimpleNamespace(home=home, proc=proc, units=units, stable=stable, live=live, old=old,
                        old_venv=old_venv, bundles=bundles)
    for kind in ("feishu", "wechat"):
        _legacy_unit(c, kind, old, old_venv)
    return c


def _install(c, kind, sha, env, *, configure=True):
    package = c.home / "gateways" / kind / sha
    (package / "agent").mkdir(parents=True)
    unit = c.units[f"boyi-{kind}-gateway"]
    body = f"WorkingDirectory={package}/agent\nExecStart={env}/bin/python -B -m {kind}.gateway\n".encode()
    from deploy.slots import gateway_bundle as bundle

    files = {p: b"fixture==1\n" for p in bundle.LOCKS}
    locks = {p: hashlib.sha256(data).hexdigest() for p, data in files.items()}
    (c.home / ".boyi-deploy").mkdir(mode=0o700, exist_ok=True)
    bundle._archive_locks(c.home, locks, files)
    c.bundles[package] = dict(kind=kind, sha=sha, venv=str(env), locks=locks,
                              unit_sha256=hashlib.sha256(body).hexdigest())
    if configure:
        unit["WorkingDirectory"] = str(package / "agent")
        Path(unit["FragmentPath"]).write_bytes(body)
        _gateway_runtime(c, unit, env)
    return package


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
def test_legacy_gateway_rejects_unverified_dropins_even_when_stopped(census, kind):
    unit = census.units[f"boyi-{kind}-gateway"]
    assert (unit["MainPID"] == "0") == (kind == "wechat")
    assert census.old in refs.collect_references(census.home)
    unit["DropInPaths"] = str(census.home / "unexpected.conf")
    with pytest.raises(ReleaseBlocked, match="release_references_unverified"):
        refs.collect_references(census.home)


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
@pytest.mark.parametrize("reason", [
    "fragment", "missing", "symlink", "hardlink", "owner", "mode", "changed-sha", "pythonpath",
    "other-channel", "exec", "extra", "bad-lock", "marker", "rebound",
])
def test_legacy_gateway_unit_and_both_lock_bindings_are_mandatory(census, monkeypatch, kind, reason):
    c = census
    unit = c.units[f"boyi-{kind}-gateway"]
    fragment = Path(unit["FragmentPath"])
    text = fragment.read_text()
    if reason == "fragment":
        unit["FragmentPath"] = str(c.home / fragment.name)
    elif reason == "missing":
        fragment.unlink()
    elif reason == "symlink":
        fragment.symlink_to(fragment.rename(c.home / "redirected.service"))
    elif reason == "hardlink":
        (c.home / "copy.service").hardlink_to(fragment)
    elif reason == "owner":
        monkeypatch.setattr(refs, "_UNIT_UID", os.geteuid() + 1)
    elif reason == "mode":
        fragment.chmod(0o664)
    elif reason == "changed-sha":
        fragment.write_text(text.replace(c.old.name, c.live.name))
    elif reason == "pythonpath":
        fragment.write_text(text.replace("PYTHONPATH=", f"PYTHONPATH={c.live}:"))
    elif reason == "other-channel":
        fragment.write_text(text.replace(f"BOYI_GATEWAY_SERVICE={kind}", "BOYI_GATEWAY_SERVICE=other"))
    elif reason == "exec":
        fragment.write_text(text.replace(str(c.old_venv), str(c.stable)))
    elif reason == "extra":
        fragment.write_text(text.replace("[Install]", "ExecStartPre=/bin/true\n[Install]"))
    elif reason == "bad-lock":
        (c.old / "console/requirements.lock").write_text("console==2\n")
    elif reason == "marker":
        (c.old_venv / refs.runtime.LEGACY_MARKER).unlink()
    elif reason == "rebound":
        # Even a consistent pair of edited unit and release metadata cannot change the locked environment.
        atomic_json(c.old / "release.json", {"venv": str(c.stable)})
        fragment.write_text(text.replace(str(c.old_venv), str(c.stable)))
    with pytest.raises(ReleaseBlocked, match="release_references_unverified"):
        refs.collect_references(c.home)


@pytest.mark.parametrize("change", ["exe", "unproved", "foreign", "mixed"])
def test_legacy_gateway_same_directory_still_requires_live_runtime_evidence(census, change):
    c = census
    process = c.proc / c.units["boyi-feishu-gateway"]["MainPID"]
    if change == "exe":
        (process / "exe").unlink()
        (process / "exe").symlink_to(c.stable / "bin/python")
    else:
        foreign = f"0-1 r-xp 00000000 08:00 1 {c.stable}/lib/module.so\n"
        if change != "mixed":
            (process / "maps").write_text("")
        if change != "unproved":
            with (process / "maps").open("a") as stream:
                stream.write(foreign)
    with pytest.raises(ReleaseBlocked, match="release_references_unverified"):
        refs.collect_references(c.home)


def test_inactive_gateway_cannot_change_to_another_valid_unit_during_census(census, monkeypatch):
    c = census
    other, venv = _legacy_release(c.home, "c")
    scan = refs._processes

    def change(*args):
        scan(*args)
        _legacy_unit(c, "wechat", other, venv)

    monkeypatch.setattr(refs, "_processes", change)
    with pytest.raises(ReleaseBlocked, match="release_references_unverified"):
        refs.collect_references(c.home)


def test_receiver_unit_replaced_during_open_invalidates_the_scan(census, monkeypatch):
    target = Path(census.units["boyi-wechat-gateway"]["FragmentPath"])
    other = target.with_suffix(".replacement")
    other.write_bytes(target.read_bytes())
    original = os.open

    def replace(path, *args, **kwargs):
        if path == target:
            other.replace(target)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", replace)
    with pytest.raises(ReleaseBlocked, match="release_references_unverified"):
        refs.collect_references(census.home)
    assert not other.exists()


def test_unproven_legacy_restart_stops_environment_write_and_retirement(census, monkeypatch):
    from deploy.slots import retirement
    from tests.test_slot_sqlite_runtime import _snapshot

    c = census
    victim = _release(c.home, "f")
    candidate = _env(c.home, "1")
    c.units["boyi-wechat-gateway"]["DropInPaths"] = "unknown.conf"
    monkeypatch.setattr(refs, "require_release_lock", lambda *a: None)
    monkeypatch.setattr(retirement, "confirmed_history", lambda *a: None)
    monkeypatch.setattr(retirement, "quarantine_for_removal", lambda *a, **kw: pytest.fail("unsafe removal"))
    manager = SimpleNamespace(root=c.home / ".boyi-deploy/v3", record={},
                              platform=SimpleNamespace(check_resources=lambda **kw: None))
    before = _snapshot(c.home)
    with pytest.raises(ReleaseBlocked, match="^release_references_unverified$"):
        refs.require_unused_environment(c.home, candidate)
    with pytest.raises(ReleaseBlocked, match="^release_references_unverified$"):
        retirement._discard(manager, victim, victim.stat(), {}, {}, stage=False)
    assert _snapshot(c.home) == before


def test_runtime_references_and_inactive_restart_targets(census):
    c = census
    offline, inactive_venv = _legacy_release(c.home, "c")
    _legacy_unit(c, "wechat", offline, inactive_venv)
    unused = _release(c.home, "d")
    stage = c.home / ".boyi-deploy/release-task"
    stage.mkdir(parents=True)
    linked = _release(c.home, "e")
    (c.home / ".boyi-maintenance/retention").mkdir(parents=True)
    (c.home / ".boyi-maintenance/retention/current").symlink_to(linked)
    worker = _process(c.proc, os.getpid() + 500, c.home)
    (worker / "fd/4").symlink_to(stage / "file with spaces (deleted)")
    exe = _env(c.home, "1")
    (worker / "exe").unlink()
    (worker / "exe").symlink_to(exe / "bin/python")
    mapped = _env(c.home, "2")
    (worker / "maps").write_text(f"0-1 r-xp 00000000 08:00 1 {mapped}/lib/native ext.so\n")
    fd_only = _release(c.home, "f")
    (worker / "fd/5").symlink_to(fd_only / "agent")
    observed = refs.collect_references(c.home)
    assert unused not in observed
    assert observed == {
        c.live, c.old, offline, linked, stage, fd_only, exe, mapped, c.stable,
        c.old_venv, inactive_venv,
        *(c.home / ".boyi-venvs" / ("runtime-deps-" + ch * 64) for ch in "aef"),
    }


def test_independent_receivers_keep_offline_and_prepared_environments(census):
    c = census
    packages = {}
    for kind, ch in (("feishu", "a"), ("wechat", "b"), ("wechat", "c")):
        env = _env(c.home, str(len(packages) + 1))
        directory = _install(c, kind, ch * 40, env, configure=ch != "c")
        packages[directory] = env
        if ch == "c":
            continue
        unit = c.units[f"boyi-{kind}-gateway"]
        if unit["MainPID"] != "0":
            cwd = c.proc / unit["MainPID"] / "cwd"
            cwd.unlink()
            cwd.symlink_to(directory / "agent")
    observed = refs.collect_references(c.home)
    assert set(packages) | set(packages.values()) <= observed
    assert c.old not in observed
    assert c.old_venv not in observed
    (c.home / "gateways/wechat/.incoming").mkdir()
    with pytest.raises(ReleaseBlocked):
        refs.collect_references(c.home)


@pytest.mark.parametrize(("field", "value"), [
    ("User", "root"), ("LoadState", "not-found"), ("NeedDaemonReload", "yes"),
    ("ControlPID", "100"), ("ActiveState", "activating"), ("MainPID", "0"),
    ("Id", "agent.service"), ("WorkingDirectory", "/"),
])
def test_unverified_service_blocks_sweep(census, field, value):
    census.units["boyi-feishu-gateway"][field] = value
    with pytest.raises(ReleaseBlocked):
        refs.collect_references(census.home)


@pytest.mark.parametrize("reason", [
    "missing-service", "missing-process", "unreadable-process", "changed-pid", "runtime-mismatch",
    "slot-mismatch", "missing-release-metadata", "venv-escape", "missing-interpreter", "dangling-link",
])
def test_uncertainty_blocks_whole_sweep(census, reason, monkeypatch):
    c = census
    gateway = c.units["boyi-feishu-gateway"]
    main = c.proc / gateway["MainPID"]
    if reason == "missing-service":
        del c.units["boyi-history-retention"]
    elif reason == "missing-process":
        gateway["MainPID"] = "99999999"
    elif reason == "unreadable-process":
        (main / "maps").unlink()
    elif reason == "changed-pid":
        old_run = refs.run

        def changing(*args, **kwargs):
            output = old_run(*args, **kwargs)
            gateway["MainPID"] = "99999999"
            return output

        monkeypatch.setattr(refs, "run", changing)
    elif reason == "runtime-mismatch":
        gateway["WorkingDirectory"] = str(c.live / "agent")
    elif reason == "slot-mismatch":
        cwd = c.proc / c.units["console-green"]["MainPID"] / "cwd"
        cwd.unlink()
        cwd.symlink_to(c.home)
    elif reason == "missing-release-metadata":
        (c.old / "release.json").unlink()
    elif reason == "venv-escape":
        atomic_json(c.old / "release.json", {"venv": str(c.home)})
    elif reason == "missing-interpreter":
        (c.stable / "bin/python").unlink()
    elif reason == "dangling-link":
        (c.home / "agent/runtime").symlink_to(c.home / "missing")
    with pytest.raises(ReleaseBlocked):
        refs.collect_references(c.home)


def test_incomplete_proc_visibility_and_identity_change(census, monkeypatch):
    original = refs._identity
    calls = []

    def reused(directory):
        start = original(directory)
        if directory.name == str(os.getpid()):
            calls.append(start)
            return start + len(calls)
        return start

    monkeypatch.setattr(refs, "_identity", reused)
    with pytest.raises(ReleaseBlocked):
        refs.collect_references(census.home)
    monkeypatch.setattr(refs, "_identity", lambda process: None)
    with pytest.raises(ReleaseBlocked):
        refs.collect_references(census.home)


def _transition(c, kind):
    venv = c.old_venv
    package = _install(c, kind, c.old.name, venv)
    unit = c.units[f"boyi-{kind}-gateway"]
    other = "wechat" if kind == "feishu" else "feishu"
    _install(c, other, c.live.name, c.stable)
    other_unit = c.units[f"boyi-{other}-gateway"]
    if kind == "wechat":
        unit.update(ActiveState="active", MainPID=other_unit["MainPID"])
        other_unit.update(ActiveState="inactive", MainPID="0")
    process = c.proc / unit["MainPID"]
    _gateway_runtime(c, unit, venv)
    return package, process, venv, unit


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
def test_next_start_keeps_both_roots_until_incumbent_exits(census, kind):
    c = census
    package, process, venv, _ = _transition(c, kind)
    assert {c.old, package, venv} <= refs.collect_references(c.home)
    (process / "cwd").unlink()
    (process / "cwd").symlink_to(package / "agent")
    observed = refs.collect_references(c.home)
    assert c.old not in observed
    assert {package, venv} <= observed


@pytest.mark.parametrize("reason", [
    "wrong-release", "wrong-kind", "wrong-package-sha", "wrong-env", "wrong-exe",
    "missing-runtime-evidence", "other-runtime", "unexpected-cwd",
    "fragment", "drop-in", "unit-digest", "unit-symlink", "unit-owner", "unit-mode",
])
def test_mismatched_transition_blocks_sweep(census, reason, monkeypatch):
    c = census
    package, process, venv, unit = _transition(c, "feishu")
    fragment = Path(unit["FragmentPath"])
    if reason == "wrong-release":
        (process / "cwd").unlink()
        (process / "cwd").symlink_to(c.live / "agent")
    elif reason == "wrong-kind":
        c.bundles[package]["kind"] = "wechat"
    elif reason == "wrong-package-sha":
        c.bundles[package]["sha"] = c.live.name
    elif reason == "wrong-env":
        atomic_json(c.old / "release.json", {"venv": str(c.stable)})
    elif reason == "wrong-exe":
        (process / "exe").unlink()
        (process / "exe").symlink_to(c.home / "unknown")
    elif reason == "missing-runtime-evidence":
        (process / "maps").write_text("")
    elif reason == "other-runtime":
        (process / "fd/5").symlink_to(c.stable / "bin/python")
    elif reason == "unexpected-cwd":
        (process / "cwd").unlink()
        (process / "cwd").symlink_to(c.old / "console")
    elif reason == "fragment":
        unit["FragmentPath"] = str(c.home / fragment.name)
    elif reason == "drop-in":
        unit["DropInPaths"] = str(c.home / "override.conf")
    elif reason == "unit-digest":
        fragment.write_text(f"WorkingDirectory={package}/agent\nEnvironment=PYTHONPATH={c.old}\n")
    elif reason == "unit-symlink":
        copy = fragment.with_suffix(".copy")
        fragment.rename(copy)
        fragment.symlink_to(copy)
    elif reason == "unit-owner":
        monkeypatch.setattr(refs, "_UNIT_UID", os.geteuid() + 1)
    elif reason == "unit-mode":
        fragment.chmod(0o664)
    with pytest.raises(ReleaseBlocked):
        refs.collect_references(c.home)


def _session(c, monkeypatch, kind, hierarchy="v1", *, denied="cwd", managed=False):
    """Emulate kernel ownership separately from the uid of fixture files."""
    uid = os.geteuid() or 1000
    monkeypatch.setattr(os, "geteuid", lambda: uid)
    prefix = f"/user.slice/user-{uid}.slice"
    pam = kind == "(sd-pam)"
    service = f"user@{uid}.service" if pam else "sshd.service"
    service_group = f"{prefix}/{service}" if pam else "/system.slice/sshd.service"
    session_group = service_group + "/init.scope" if pam else prefix + "/session-48966.scope"
    cgroup = "1:name=systemd:" if hierarchy == "v1" else "0::"
    base = os.getpid() + 800
    owners = {}

    def register(pid, name, parent, owner, group):
        directory = c.proc / str(pid)
        if not directory.exists():
            _process(c.proc, pid, c.home)
        owners[directory] = owner
        (directory / "status").write_text(
            f"Name:\t{name}\nState:\tS (sleeping)\nPPid:\t{parent}\nUid:\t{owner}\t{owner}\t{owner}\t{owner}\n"
        )
        (directory / "cgroup").write_text(f"4:cpu:/example\n{cgroup}{group}\n")
        return directory

    master = register(base, "systemd" if pam else "sshd", 1, uid if pam else 0,
                      session_group if pam else service_group)
    parent = master if pam else register(base + 1, "sshd", base, 0, session_group)
    pid = int(c.units["agent"]["MainPID"]) if managed else base + 2
    helper = register(pid, kind, int(parent.name), uid, session_group)
    owners[helper / "cwd"] = 0
    worker = register(base + 3, "python", pid, uid, session_group)
    release = _release(c.home, "e")
    (worker / "fd/4").symlink_to(release / "agent")
    original_stat = Path.stat
    original_link = os.readlink
    original_run = refs.run
    state = SimpleNamespace(helper=helper, parent=parent, master=master, worker=worker, owners=owners,
                            uid=uid, release=release, check=None, calls=0,
                            unit=f"MainPID={base}\nControlGroup={service_group}")

    def fake_stat(path, *args, **kwargs):
        info = original_stat(path, *args, **kwargs)
        if path.is_relative_to(c.home) or path.is_relative_to(c.proc):
            return os.stat_result((*info[:4], owners.get(path, uid), *info[5:]))
        return info

    def readlink(path, *args, **kwargs):
        if path == helper / denied:
            raise PermissionError(13, "proc read denied")
        return original_link(path, *args, **kwargs)

    def show(*args, timeout):
        if args[-1] == service:
            assert args == ("systemctl", "show", "--no-pager", "--property=MainPID,ControlGroup", service)
            assert timeout == 5
            state.calls += 1
            if state.check:
                state.check()
            return state.unit
        return original_run(*args, timeout=timeout)

    monkeypatch.setattr(Path, "stat", fake_stat)
    monkeypatch.setattr(os, "readlink", readlink)
    monkeypatch.setattr(refs, "run", show)
    return state


@pytest.mark.parametrize("kind", ["(sd-pam)", "sshd"])
@pytest.mark.parametrize("hierarchy", ["v1", "v2"])
def test_only_verified_login_helper_is_exempt_and_children_still_count(census, monkeypatch, kind, hierarchy):
    session = _session(census, monkeypatch, kind, hierarchy)
    assert session.release in refs.collect_references(census.home)
    assert session.calls == 1


@pytest.mark.parametrize(("kind", "reason"), [
    ("(sd-pam)", "user-cwd"), ("sshd", "managed"), ("(sd-pam)", "not-cwd"),
    ("sshd", "name"), ("(sd-pam)", "parent-name"), ("sshd", "parent-uid"),
    ("(sd-pam)", "saved-uid"), ("sshd", "master-group"), ("sshd", "master-name"),
    ("(sd-pam)", "parent-ppid"), ("sshd", "master-ppid"), ("(sd-pam)", "helper-group"),
    ("sshd", "not-session"), ("sshd", "cgroup-conflict"), ("(sd-pam)", "systemd-pid"),
    ("sshd", "systemd-group"), ("(sd-pam)", "changed-helper"), ("sshd", "changed-parent"),
    ("sshd", "changed-master"), ("sshd", "unknown-child"),
])
def test_unproven_login_helper_or_child_blocks_cleanup(census, monkeypatch, kind, reason):
    session = _session(census, monkeypatch, kind, managed=reason == "managed",
                       denied="exe" if reason == "not-cwd" else "cwd")

    def replace(path, old, new):
        data = path.read_text()
        assert old in data
        path.write_text(data.replace(old, new))

    if reason == "user-cwd":
        session.owners[session.helper / "cwd"] = session.uid
    elif reason == "name":
        replace(session.helper / "status", "sshd", "python")
    elif reason == "parent-name":
        replace(session.parent / "status", "systemd", "python")
    elif reason == "parent-uid":
        session.owners[session.parent] = session.uid
        replace(session.parent / "status", "Uid:\t0\t0\t0\t0", "Uid:" + f"\t{session.uid}" * 4)
    elif reason == "saved-uid":
        replace(session.helper / "status", "Uid:" + f"\t{session.uid}" * 4,
                "Uid:" + f"\t{session.uid}" * 2 + f"\t0\t{session.uid}")
    elif reason == "master-group":
        replace(session.master / "cgroup", "/system.slice/", "/user.slice/")
    elif reason == "master-name":
        replace(session.master / "status", "sshd", "python")
    elif reason in ("parent-ppid", "master-ppid"):
        replace(session.master / "status", "PPid:\t1", "PPid:\t2")
    elif reason == "helper-group":
        replace(session.helper / "cgroup", "/init.scope", "/other.scope")
    elif reason == "not-session":
        for directory in (session.helper, session.parent):
            replace(directory / "cgroup", "/session-48966", "/app-42")
    elif reason == "cgroup-conflict":
        with (session.helper / "cgroup").open("a") as output:
            output.write("0::/inconsistent\n")
    elif reason == "systemd-pid":
        session.unit = session.unit.replace(f"MainPID={session.master.name}", "MainPID=1")
    elif reason == "systemd-group":
        session.unit = session.unit.replace("/system.slice", "/other.slice")
    elif reason.startswith("changed-"):
        node = getattr(session, reason.removeprefix("changed-"))
        session.check = lambda: replace(node / "stat", "12345", "12346")
    elif reason == "unknown-child":
        (session.worker / "maps").unlink()
    with pytest.raises(ReleaseBlocked):
        refs.collect_references(census.home)


def test_required_lock_must_match_the_exclusive_release_description(tmp_path):
    import fcntl

    control = tmp_path / "v3"
    path = tmp_path / "release.lock"
    with path.open("a") as owner, path.open("a") as rival, (tmp_path / "other").open("a") as other:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        refs.require_release_lock(control, owner.fileno())
        for stream in (rival, other):
            with pytest.raises(ReleaseBlocked, match="missing_release_lock"):
                refs.require_release_lock(control, stream.fileno())


@pytest.mark.parametrize("source", [
    "previous", "prepared-feishu", "disabled-wechat", "transition-feishu", "transition-wechat",
    "mapped", "self-fd", "receipt", "agent", "maintenance", "inactive-legacy", "unused",
])
def test_sqlite_write_requires_absence_from_every_restart_and_runtime_root(census, monkeypatch, source):
    c = census
    control = c.home / ".boyi-deploy/v3"
    control.mkdir(mode=0o700, parents=True)
    monkeypatch.setattr(refs, "require_release_lock", lambda root: None)
    atomic_json(control / "handover.json", {"phase": "complete"})
    previous = _release(c.home, "c")
    for kind, root, slot in (("current", c.live, "A"), ("previous", previous, "B")):
        atomic_json(control / f"{kind}.json", {
            name: dict(service=name, slot=slot, sha=root.name, epoch=1) for name in ("agent", "console")
        })
    candidate = _env(c.home, "1")
    if source == "previous":
        atomic_json(previous / "release.json", {"venv": str(candidate)})
    elif source == "prepared-feishu":
        _install(c, "feishu", "d" * 40, candidate, configure=False)
    elif source == "disabled-wechat":
        assert c.units["boyi-wechat-gateway"]["ActiveState"] == "inactive"
        _install(c, "wechat", "d" * 40, candidate)
    elif source.startswith("transition-"):
        _, _, candidate, _ = _transition(c, source.split("-")[1])
    elif source == "inactive-legacy":
        tree, candidate = _legacy_release(c.home, "d")
        _legacy_unit(c, "wechat", tree, candidate)
    elif source == "mapped":
        worker = _process(c.proc, os.getpid() + 500, c.home)
        (worker / "maps").write_text(f"0-1 r-xp 00000000 08:00 1 {candidate}/lib/native.so\n")
    elif source == "self-fd":
        (c.proc / str(os.getpid()) / "fd/4").symlink_to(candidate / "bin/python")
    elif source in {"receipt", "agent"}:
        link = c.home / ("console" if source == "receipt" else "agent") / ".venv"
        link.unlink()
        link.symlink_to(candidate)
    elif source == "maintenance":
        link = c.home / ".boyi-maintenance/retention/current"
        link.parent.mkdir(parents=True)
        link.symlink_to(candidate)
    if source == "unused":
        refs.require_unused_environment(c.home, candidate)
    else:
        with pytest.raises(ReleaseBlocked, match="channel_environment_in_use"):
            refs.require_unused_environment(c.home, candidate)
    assert (candidate / "bin/python").is_file()


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
def test_exact_v2_receiver_reference_before_during_and_after_directory_transition(census, monkeypatch, kind):
    from deploy.slots import gateway_bundle as bundle
    from tests.test_gateway_bundle import _v2_fixture
    from tests.test_slot_sqlite_runtime import _snapshot

    c = census
    sha = "d" * 40
    tree, package, digest, legacy, venv, _ = _v2_fixture(c.home, kind, sha)
    meta = bundle.prepare_bundle(kind, sha, digest, home=c.home)
    monkeypatch.setattr(refs, "verify_bundle", bundle.verify_bundle)
    archive = bundle._lock_archive(c.home, meta["locks"])
    archive.rename(c.home / "before-archive")
    with monkeypatch.context() as m:
        m.setattr(bundle.subprocess, "run", lambda *a, **kw: pytest.fail("cleanup launched a process"))
        before = _snapshot(c.home)
        assert {package, tree, venv} <= refs.collect_references(c.home)
        assert before == _snapshot(c.home)
    assert bundle.prepare_bundle(kind, sha, digest, home=c.home) == meta
    monkeypatch.setattr(bundle.subprocess, "run", lambda *a, **kw: pytest.fail("cleanup launched a process"))
    protected = refs.collect_references(c.home)
    assert {package, venv} <= protected and legacy not in protected and tree not in protected

    # daemon-reload points to the new package, but the incumbent still uses
    # that SHA's release directory. Neither root may be retired yet.
    unit = c.units[f"boyi-{kind}-gateway"]
    unit.update(WorkingDirectory=str(package / "agent"))
    Path(unit["FragmentPath"]).write_bytes((package / unit["Id"]).read_bytes())
    if unit["MainPID"] == "0":
        unit.update(ActiveState="active", MainPID=str(os.getpid() + 999))
        _process(c.proc, int(unit["MainPID"]), tree / "agent")
    proc = c.proc / unit["MainPID"]
    for link, target in (("cwd", tree / "agent"), ("exe", (venv / "bin/python").resolve(strict=True))):
        (proc / link).unlink()
        (proc / link).symlink_to(target)
    (proc / "maps").write_text(f"0-1 r-xp 00000000 08:00 1 {venv}/lib/module.so\n")
    assert {package, tree, venv} <= refs.collect_references(c.home)
    (proc / "cwd").unlink()
    (proc / "cwd").symlink_to(package / "agent")
    protected = refs.collect_references(c.home)
    assert {package, venv} <= protected and tree not in protected
    (venv / ".boyi-runtime.json").unlink()
    before = _snapshot(c.home)
    with pytest.raises(ReleaseBlocked, match="release_references_unverified"):
        refs.collect_references(c.home)
    assert _snapshot(c.home) == before
