"""Independent-service identity checks only use isolated fixture paths and mocked control replies."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.slots import release_references as refs
from shared.release_slot import ReleaseBlocked
from tests.test_release_references import _install, _legacy_unit, _process, census  # noqa: F401
from tests.test_slot_sqlite_runtime import _locks, _snapshot

REPO = Path(__file__).resolve().parents[1]


def _fixture(c, monkeypatch):
    from deploy.slots import independent

    for path in independent.RECEIPT_FILES:
        target = c.home / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("unchanged")
    locks = _locks(c.home, (c.home, c.home))
    digest = independent.runtime.joint_digest(locks)
    c.stable = c.stable.rename(c.stable.parent / ("runtime-deps-" + digest))
    (c.stable / independent.runtime.LEGACY_MARKER).write_text(digest + "\n")
    for name in ("agent", "console"):
        link = c.home / name / ".venv"
        link.unlink()
        link.symlink_to(c.stable)
    (c.stable / "bin/python").chmod(0o700)
    reader = c.live
    for path in ("agent/agent/channel_inbox.py", "agent/feishu/gateway_inbox.py", "agent/agent/wechat_bot/gateway.py"):
        (reader / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / path, reader / path)
    for index, kind in enumerate(("feishu", "wechat")):
        state = c.home / independent.STATE[kind]
        state.mkdir(mode=0o700, parents=True)
        package = _install(c, kind, ("cd"[index]) * 40, c.stable)
        for path in ("agent/agent/channel_inbox.py", independent.INBOX_MODULE[kind]):
            (package / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(reader / path, package / path)
        c.bundles[package]["source_digest"] = "9" * 64
        unit = c.units["boyi-" + kind + "-gateway"]
        unit.update(ActiveState="active", MainPID=str(os.getpid() + 601 + index))
        _process(c.proc, int(unit["MainPID"]), package / "agent")
    for name in ("receipt-share", "boyi-feishu-gateway", "boyi-wechat-gateway"):
        proc = c.proc / c.units[name]["MainPID"]
        (proc / "exe").unlink()
        (proc / "exe").symlink_to(c.stable / "bin/python")
        (proc / "maps").write_text(f"0-1 r-xp 0 0:0 0 {c.stable}/lib/module.so\n")
    # Routine continuity checks must not depend on an unrelated maintenance
    # service. The full write/cleanup census has separate, stricter tests.
    def show(*args, timeout):
        names = ["receipt-share", "boyi-feishu-gateway", "boyi-wechat-gateway"]
        assert set(args[5:]) == {name + ".service" for name in names}
        return "\n\n".join("\n".join(f"{key}={value}" for key, value in c.units[name].items())
                           for name in names)
    monkeypatch.setattr(refs, "run", show)
    probe = Mock(return_value=b"")
    monkeypatch.setattr(independent, "request", probe)
    status = dict(state="active", evidence={"channel_modes": 3}, blockers={})
    return SimpleNamespace(capture=lambda: independent.capture(c.home, status, [reader]), status=status,
                           reader=reader, probe=probe, module=independent)


@pytest.mark.parametrize("change", [
    "none", "receipt_pid", "receipt_birth", "receipt_link", "receipt_file", "bad_404", "event_protocol",
    "unsupported_card", "heartbeat", "lock", "channel_mode", "gateway_stopped", "next_unit", "state_directory",
    "unknown_heartbeat", "missing_status", "wrong_executable", "bad_original_marker", "different_mapping",
    "unproven_gateway",
])
def test_independent_service_proof_blocks_or_changes_before_cleanup(census, monkeypatch, change):  # noqa: F811
    c = census
    fixture = _fixture(c, monkeypatch)
    snapshot = fixture.capture()
    assert len(snapshot) == 64
    fixture.probe.assert_called_once_with(8766, "/r/AAAAAAAAAAAAAAAAAAAAAA", expected=(404,))
    service = c.units["receipt-share"]
    gateway = c.units["boyi-feishu-gateway"]
    if change == "receipt_pid":
        service["MainPID"] = "123456"
    elif change == "receipt_birth":
        p = c.proc / service["MainPID"] / "stat"
        p.write_text(p.read_text().replace("12345", "54321"))
    elif change == "receipt_link":
        link = c.home / "agent/.venv"
        link.unlink()
        link.symlink_to(c.home / "missing")
    elif change == "bad_original_marker":
        (c.stable / fixture.module.runtime.LEGACY_MARKER).unlink()
    elif change in ("different_mapping", "unproven_gateway"):
        proc = c.proc / gateway["MainPID"]
        target = c.proc / "base"
        target.touch(mode=0o700)
        (c.stable / "bin/python").unlink()
        (c.stable / "bin/python").symlink_to(target)
        for name in ("receipt-share", "boyi-feishu-gateway", "boyi-wechat-gateway"):
            exe = c.proc / c.units[name]["MainPID"] / "exe"
            exe.unlink()
            exe.symlink_to(target)
        (proc / "maps").write_text("" if change == "unproven_gateway" else
                                   f"0-1 r-xp 0 0:0 0 {c.home}/.boyi-venvs/wrong/lib/module.so\n")
    elif change == "receipt_file":
        (c.home / "console/receipt_share_server.py").write_text("changed")
    elif change == "bad_404":
        fixture.probe.side_effect = ReleaseBlocked("probe_failed")
    elif change == "event_protocol":
        (fixture.reader / "agent/agent/channel_inbox.py").write_text("_PROTOCOL = 2\n")
    elif change == "unsupported_card":
        source = fixture.reader / "agent/feishu/gateway_inbox.py"
        source.write_text(source.read_text().replace(', "order_card"', ''))
    elif change == "unknown_heartbeat":
        fixture.status["blockers"] = {"wechat_inbox_unverified": 1}
    elif change in {"heartbeat", "lock"}:
        fixture.status["blockers"] = {"feishu_gateway_unverified" if change == "heartbeat"
                                      else "wechat_gateway_unverified": 1}
    elif change == "channel_mode":
        fixture.status["evidence"]["channel_modes"] = 1
    elif change == "gateway_stopped":
        gateway.update(ActiveState="inactive", MainPID="0")
    elif change == "next_unit":
        Path(gateway["FragmentPath"]).write_text("changed")
    elif change == "state_directory":
        state = c.home / fixture.module.STATE["wechat"]
        state.rename(c.home / "previous")
        state.mkdir(mode=0o700)
    elif change == "missing_status":
        fixture.status["blockers"] = {"status_unavailable": 1}
    elif change == "wrong_executable":
        path = c.proc / service["MainPID"] / "exe"
        path.unlink()
        path.symlink_to(c.proc / "other")
    before = _snapshot(c.home)
    if change == "none":
        assert fixture.capture() == snapshot
    elif change in {"receipt_birth", "receipt_file", "state_directory"}:
        assert fixture.capture() != snapshot
    else:
        with pytest.raises(ReleaseBlocked):
            fixture.capture()
    assert before == _snapshot(c.home)


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
@pytest.mark.parametrize("active", [True, False])
def test_legacy_service_capture_proves_the_exact_next_start_even_if_disabled(
    census, monkeypatch, kind, active,  # noqa: F811
):
    c = census
    fixture = _fixture(c, monkeypatch)
    for name in ("agent/agent/channel_inbox.py", fixture.module.INBOX_MODULE[kind]):
        (c.old / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(c.live / name, c.old / name)
    unit = _legacy_unit(c, kind, c.old, c.old_venv)
    if active:
        cwd = c.proc / unit["MainPID"] / "cwd"
        cwd.unlink()
        cwd.symlink_to(c.old / "agent")
    else:
        unit.update(ActiveState="inactive", MainPID="0")
        fixture.status["evidence"]["channel_modes"] = 2 if kind == "feishu" else 1
    assert fixture.capture() == fixture.capture()
    fragment = Path(unit["FragmentPath"])
    fragment.write_text(fragment.read_text().replace(str(c.old_venv), str(c.stable)))
    before = _snapshot(c.home)
    with pytest.raises(ReleaseBlocked):
        fixture.capture()
    assert before == _snapshot(c.home)


def test_404_and_managed_file_list_match_the_maintenance_probe():
    from deploy.slots import independent
    script = (REPO / "agent/deploy/remote_release.sh").read_text()
    assert 'RECEIPT_SHARE_HEALTH_URL="http://127.0.0.1:8766' + independent.GONE_LINK + '"' in script
    assert tuple(script.split("RECEIPT_SHARE_FILES=(\n")[1].split("\n)")[0].split()) == independent.RECEIPT_FILES


@pytest.mark.parametrize("scenario", ["opt_out", "active_mode", "orphaned_unit", "unloaded_receipt"])
def test_optional_uninstalled_receiver_requires_explicitly_disabled_mode(census, monkeypatch, scenario):  # noqa: F811
    c = census
    fixture = _fixture(c, monkeypatch)
    fixture.status["evidence"]["channel_modes"] = 3 if scenario == "active_mode" else 1
    unit = c.units["boyi-wechat-gateway" if scenario != "unloaded_receipt" else "receipt-share"]
    unit.update(ActiveState="inactive", LoadState="not-found", MainPID="0", User="", WorkingDirectory="",
                FragmentPath="leftover" if scenario == "orphaned_unit" else "")
    before = _snapshot(c.home)
    if scenario == "opt_out":
        assert len(fixture.capture()) == 64
    else:
        with pytest.raises(ReleaseBlocked):
            fixture.capture()
    assert _snapshot(c.home) == before
