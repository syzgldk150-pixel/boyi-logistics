"""Offline systemd validation. Never execute the maintenance script or start services."""
import configparser
from pathlib import Path
import shutil
import subprocess

import pytest


UNITS = Path(__file__).resolve().parents[1] / "agent" / "deploy" / "retention"
NAME = "boyi-history-retention"
ANALYZE = shutil.which("systemd-analyze")


def _unit(kind):
    text = (UNITS / f"{NAME}.{kind}").read_text(encoding="utf-8")
    unit = configparser.ConfigParser(interpolation=None)
    unit.optionxform = str
    unit.read_string(text)
    return unit


def test_maintenance_is_read_only_on_disk_and_invokes_python_directly():
    settings = _unit("service")["Service"]
    assert settings["ExecStart"] == (
        "/home/boyce/agent/.venv/bin/python -B -E -s "
        "/home/boyce/.boyi-maintenance/retention/current/history_retention.py --apply"
    )
    assert [key for key in settings if key.startswith(("Exec", "Environment"))] == ["ExecStart"]
    assert settings["ProtectSystem"] == "strict" and settings["ProtectHome"] == "read-only"
    assert not set(settings) & {
        "ReadWritePaths", "ReadWriteDirectories", "PrivateTmp", "BindPaths", "TemporaryFileSystem",
        "StateDirectory", "CacheDirectory", "LogsDirectory", "RuntimeDirectory",
    }


def test_maintenance_is_unprivileged_bounded_and_independent_of_application_units():
    service, timer = _unit("service"), _unit("timer")
    assert service.sections() == ["Unit", "Service"]
    for unit in (service, timer):
        assert set(unit["Unit"]) <= {"Description", "Wants", "After"}
        for key in ("Wants", "After"):
            assert unit["Unit"].get(key, "network-online.target") == "network-online.target"
    settings = service["Service"]
    assert settings["Type"] == "oneshot" and settings["Restart"] == "no"
    assert settings["User"] == settings["Group"] == "boyce"
    assert settings["WorkingDirectory"] == "/home/boyce/agent"
    assert settings["NoNewPrivileges"] == "true" and not settings["CapabilityBoundingSet"]
    assert settings["UMask"] == "0077" and settings["LimitCORE"] == "0"
    assert settings["MemoryHigh"] == "128M" and settings["MemoryMax"] == "192M"
    assert settings["MemorySwapMax"] == "0" and settings["CPUQuota"] == "20%"
    assert settings["IOSchedulingClass"] == "idle" and settings["IOWeight"] == "10"
    assert settings["TimeoutStartSec"] == "20min" and settings["TimeoutStopSec"] == "30s"
    assert settings["CPUShares"] == "100" and settings["BlockIOWeight"] == "10"
    assert settings["MemoryLimit"] == settings["MemoryMax"]
    assert dict(timer["Timer"]) == {"Unit": NAME + ".service", "Persistent": "true",
                                    "OnCalendar": "*-*-* 03:30:00 Asia/Shanghai", "AccuracySec": "1s"}
    assert dict(timer["Install"]) == {"WantedBy": "timers.target"}


@pytest.mark.skipif(not ANALYZE, reason="Requires systemd-analyze")
def test_systemd_verifies_production_files_offline_and_runs_at_shanghai_time(tmp_path):
    # A private root keeps verification independent of installed system units.
    location = tmp_path / "etc/systemd/system"
    location.mkdir(parents=True)
    names = [NAME + ".service", NAME + ".timer"]
    for name in names:
        shutil.copyfile(UNITS / name, location / name)
    for target in ("sysinit", "basic", "shutdown", "time-set", "time-sync", "timers", "network-online"):
        (location / f"{target}.target").write_text(
            f"[Unit]\nDescription=Test {target}\nDefaultDependencies=no\n", encoding="utf-8")
    python = tmp_path / "home/boyce/agent/.venv/bin/python"
    python.parent.mkdir(parents=True)
    python.touch(mode=0o755)
    # The Ubuntu 22.04 runner accepts --root only for cat-config. Give
    # verify the same private units and stub executable via a mount namespace
    # there, without modifying the production files or reading installed units.
    bwrap = shutil.which("bwrap")
    if bwrap:
        verify = [
            bwrap, "--die-with-parent", "--unshare-net", "--ro-bind", "/", "/",
            "--tmpfs", "/tmp", "--tmpfs", "/run", "--setenv", "TMPDIR", "/tmp",
            "--ro-bind", str(tmp_path / "home"), "/home",
            "--ro-bind", str(location), "/etc/systemd/system",
            "--setenv", "SYSTEMD_UNIT_PATH", "/etc/systemd/system", "--chdir", "/",
            ANALYZE, "verify",
        ]
    else:
        verify = [ANALYZE, "verify", f"--root={tmp_path}"]
    subprocess.run([*verify, "--generators=no", "--man=no", *names], check=True, timeout=10)
    plan = subprocess.run([ANALYZE, "calendar", "--iterations=2", "--base-time=2026-12-18 19:00:00 UTC",
                           _unit("timer")["Timer"]["OnCalendar"]], env={"TZ": "UTC", "LC_ALL": "C"},
                          text=True, capture_output=True, check=True, timeout=10)
    assert "2026-12-18 19:30:00 UTC" in plan.stdout and "2026-12-19 19:30:00 UTC" in plan.stdout
