"""Offline policy, startup fencing and ambiguous control failures."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.slots import cli, host, launch, provision, route
from deploy.slots.coordinator import Coordinator, atomic_json, manifest
from shared.release_slot import ReleaseBlocked, SlotControl, SlotIdentity


REPO = Path(__file__).resolve().parents[1]


def identity(path, service="agent"):
    return SlotIdentity(service, "A", "a" * 40, "active", path, 1)


@pytest.mark.parametrize("start,limit", [(True, 1024), (False, 350)])
def test_capacity_is_mandatory_for_both_modes(start, limit):
    disk = 5 * 1024**3
    host.check_budget(limit, disk, start=start)
    with pytest.raises(ReleaseBlocked, match="memory"):
        host.check_budget(limit - 1, disk, start=start)
    with pytest.raises(ReleaseBlocked, match="disk"):
        host.check_budget(limit, disk - 1, start=start)


@pytest.mark.parametrize("emergency,window", [(True, (1, 1)), (False, (60, 45))])
def test_emergency_never_relaxes_live_write_or_freshness(monkeypatch, emergency, window):
    platform = host.Host(None, None, None, emergency)
    calls = []
    monkeypatch.setattr(platform, "_writes", lambda: calls.append("writes"))
    monkeypatch.setattr(platform, "check_resources", lambda **kwargs: None)
    monkeypatch.setattr(platform, "_schedule", lambda *args: calls.append(args))
    platform.preflight("agent")
    platform.last_guard()
    assert calls == ["writes", window, "writes"]
    platform.checked -= 16
    with pytest.raises(ReleaseBlocked, match="expired"):
        platform.last_guard()
    monkeypatch.setattr(platform, "_migration", lambda *args: "protected_write_quiesce=ok running_writes=1")
    with pytest.raises(ReleaseBlocked, match="protected_writes"):
        host.Host._writes(platform)


def test_no_standby_promotion_by_systemd_or_after_reboot(tmp_path):
    old = identity(tmp_path).target()
    new = dict(old, slot="B", epoch=2, sha="b" * 40)
    journal = {"old": {"agent": old}, "new": {"agent": new}}
    assert launch.select("agent", "A", old, {}, old) == "active"
    assert launch.select("agent", "B", old, {}, new) is None
    assert launch.select("agent", "B", old, dict(journal, phase="preparing"), new) == "candidate"
    for phase in ("freezing", "releasing", "transferring", "activating", "routing", "aborting"):
        for target in (old, new):
            assert launch.select("agent", target["slot"], old, dict(journal, phase=phase), target) is None
    for phase in ("committed", "draining", "complete"):
        assert launch.select("agent", "B", new, dict(journal, phase=phase), new) == "active"
        assert launch.select("agent", "A", new, dict(journal, phase=phase), old) is None
    with pytest.raises(RuntimeError):
        launch.select("agent", "A", old, {}, dict(old, epoch=5))


def test_provisioning_keeps_fixed_service_identities_and_all_site_paths():
    for service in ("agent", "console"):
        for slot in "AB":
            unit = provision.service_file(REPO, service, slot)
            assert f"WorkingDirectory=/home/boyce/{service}" in unit
            assert "User=boyce" in unit and "Restart=on-failure" in unit
            assert unit.count("ExecStart=") == 1 and f"launch.py {service} {slot}" in unit
    site = provision.main_site(REPO)
    assert site.count("proxy_pass http://boyi_console;") == 5 and "127.0.0.1:8765" not in site
    assert site.count("proxy_next_upstream off;") == 5
    with pytest.raises(ValueError):
        route.render("B", "B;")
    assert launch.PORTS == route.PORTS
    for slot in "AB":
        conf = route.render(slot, slot)
        assert f"127.0.0.1:{route.PORTS['agent'][slot]}" in conf
        assert f"127.0.0.1:{route.PORTS['console'][slot]}" in conf
        assert "listen 127.0.0.1:9000" in conf and "proxy_next_upstream off" in conf


def test_preflight_uses_the_installed_conf_d_site_and_rejects_unsafe_files(monkeypatch):
    assert route.CONFIG == Path("/etc/nginx/conf.d/00-boyi-slots.conf")
    config, site = Mock(spec=Path), Mock(spec=Path)
    config.with_name.return_value = site
    for path in (config, site):
        path.is_symlink.return_value = False
        path.is_file.return_value = True
        path.stat.return_value = SimpleNamespace(st_uid=0, st_mode=0o644)
    site.read_text.return_value = provision.main_site(REPO)
    monkeypatch.setattr(route, "CONFIG", config)
    monkeypatch.setattr(route, "os", SimpleNamespace(geteuid=lambda: 0))
    monkeypatch.setattr(route, "subprocess", SimpleNamespace(run=Mock()))
    monkeypatch.setattr(route, "Path", Mock())
    route.Path.return_value.read_text.return_value = "123"
    monkeypatch.setattr(route, "worker_ids", lambda pid: {pid + 1})
    assert route.preflight() == {124}
    config.with_name.assert_called_once_with("boyi.homes.conf")
    for path in (config, site):
        path.is_symlink.return_value = True
        with pytest.raises(SystemExit, match="unprovisioned"):
            route.preflight()
        path.is_symlink.return_value = False
        path.stat.return_value.st_mode = 0o664
        with pytest.raises(SystemExit, match="unsafe"):
            route.preflight()
        path.stat.return_value.st_mode = 0o644
    site.read_text.return_value = (REPO / "agent/deploy/nginx/boyi.homes.conf").read_text()
    with pytest.raises(SystemExit, match="incomplete"):
        route.preflight()
    route.subprocess.run.assert_called_once()


@pytest.mark.parametrize("owner,started,expected", [(3, True, "frozen"), (4, True, "uncertain"),
                                                    (None, False, "released")])
def test_late_release_failure_observes_real_session(tmp_path, owner, started, expected):
    target = identity(tmp_path)

    def transition(action):
        if action == "release":
            raise OSError("schedule export or lock release interrupted")

    def evidence():
        return dict(owns_lock=owner == 3, owner_id=owner, session_id=3 if started else None,
                    business_started=started)

    ctl = SlotControl(target, blockers=lambda: {}, transition=transition, evidence=evidence)
    status = ctl.command(dict(target.target(), action="status"))
    frozen = ctl.command(dict(status, action="freeze"))
    with pytest.raises(ReleaseBlocked):
        ctl.command(dict(frozen, action="release"))
    state = ctl.command(dict(target.target(), action="status"))
    assert state["state"] == expected and not state["accepting"]
    with pytest.raises(ReleaseBlocked):
        ctl.command(dict(frozen, action="release"))
    if expected == "frozen":
        assert ctl.command(dict(state, action="thaw"))["accepting"]


def test_authoritative_scope_after_partial_deployment_and_rollback(tmp_path, monkeypatch, capsys):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    manager = Coordinator(root, None)
    slots = {"agent": identity(root), "console": replace(identity(root, "console"), sha="b" * 40)}
    atomic_json(manager.registry, manifest(slots))
    monkeypatch.setattr(cli, "verify_tree", lambda t: {"fingerprints": {
        "agent": t.sha[0] * 64, "console": t.sha[0] * 64, "shared": "e" * 64}})
    cli.versions(manager)
    assert capsys.readouterr().out.split()[1:] == ["a" * 64, "b" * 64, "e" * 64]
    atomic_json(manager.journal, {"phase": "routing"})
    with pytest.raises(ReleaseBlocked, match="verification"):
        cli.versions(manager)


def test_infrastructure_failure_blocks_publish_before_preparation():
    def check():
        raise ReleaseBlocked("missing_route_helper")
    platform = SimpleNamespace(check_infrastructure=check)
    for operation in ("check", "publish", "rollback"):
        with pytest.raises(ReleaseBlocked, match="missing_route_helper"):
            cli.execute(SimpleNamespace(operation=operation), SimpleNamespace(platform=platform))


def test_host_rejects_forged_writer_or_missing_channel(tmp_path):
    proof = dict(owns_lock=True, owner_id=3, session_id=3, business_started=True, wechat_ready=True)
    target = identity(tmp_path)
    host.Host.check_observation(target, {"state": "active", "evidence": proof})
    for field, value in (("owner_id", 5), ("business_started", False), ("wechat_ready", False)):
        with pytest.raises(ReleaseBlocked):
            host.Host.check_observation(target, {"state": "active", "evidence": dict(proof, **{field: value})})


@pytest.mark.parametrize("old_mode,new_mode", [(None, None), (0, None), (False, 0), (1, 2), (4, 4)])
def test_channel_mode_evidence_is_explicit_and_consistent(tmp_path, old_mode, new_mode):
    manager = Coordinator(tmp_path, None)
    old = identity(tmp_path)
    new = replace(old, slot="B")
    manager.status = {old.address: {"evidence": {"channel_modes": old_mode}},
                      new.address: {"evidence": {"channel_modes": new_mode}}}
    with pytest.raises(ReleaseBlocked, match="channel_modes_mismatch"):
        manager._same_channels({"agent": old}, {"agent": new})


@pytest.mark.parametrize("case", ["idle", "drains", "persistent", "message", "other_job", "waiting", "boot", "lock"])
def test_driver_poll_can_only_delay_readiness_until_next_verified_idle_sample(tmp_path, monkeypatch, case):
    from deploy.slots import coordinator

    target = identity(tmp_path)
    platform = Mock()
    manager = Coordinator(tmp_path, platform)
    manager.status = {}
    pause = Mock()
    monkeypatch.setattr(coordinator.time, "sleep", pause)
    poll = {"driver_job": 1, "scheduler_jobs": 1}
    if case == "message":
        poll["wechat_inbox_unverified"] = 1
    if case == "other_job":
        poll["scheduler_jobs"] = 2

    def probe(slot, *, timeout):
        assert slot == target
        return dict(boot="changed" if case == "boot" and pause.called else "same", pid=1, revision=0,
                    state="active", accepting=True, waiting=int(case == "waiting"),
                    blockers={} if case == "idle" or (case == "drains" and pause.called) else poll)

    monkeypatch.setattr(coordinator, "slot_request", probe)
    if case == "lock":
        platform.check_observation.side_effect = [None, ReleaseBlocked("unconfirmed_writer")]
    if case in ("idle", "drains"):
        manager._before_freeze(target)
        assert manager.status[target.address]["blockers"] == {}
    else:
        reason = {"lock": "unconfirmed_writer", "boot": "slot_changed"}.get(case, "business_busy")
        with pytest.raises(ReleaseBlocked, match=reason):
            manager._before_freeze(target)
    assert pause.call_count == {"drains": 1, "boot": 1, "lock": 1, "persistent": 4}.get(case, 0)
    assert platform.check_pid.call_count == 1 + pause.call_count - int(case == "boot")
