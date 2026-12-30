"""Keep the published release instructions and the executable policy in agreement."""
from pathlib import Path
import re
from unittest.mock import Mock

import pytest

from deploy import release_archive
from deploy.slots import cli, host
from deploy.slots.coordinator import Coordinator, atomic_json
from shared.release_slot import ReleaseBlocked


ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "agent/deploy"


def test_documented_thresholds_match_all_release_scopes():
    book = (DEPLOY / "slots/README.md").read_text()
    rows = re.findall(r"^\| (console|agent|shared|首次准备或未指定) \| (\d+) \|$", book, re.M)
    assert len(rows) == 4
    assert {scope: int(limit) for scope, limit in rows} == {
        **host.START_MIB_BY_SCOPE, "首次准备或未指定": host.DEFAULT_START_MIB,
    }
    assert f"运行保护线为 {host.RUNNING_MIN_MIB} MiB" in book
    assert f"下降至少 {host.START_DROP_MIB} MiB" in book
    assert f"均达到 {host.SWAP_MIB_PER_SECOND} MiB/s" in book
    memory = (ROOT / "docs/v4_memory.md").read_text()
    for name, scope in (("Console", "console"), ("Agent", "agent"), ("联合", "shared")):
        assert f"{name} {host.START_MIB_BY_SCOPE[scope]} MiB" in memory
    assert f"运行保护线为 {host.RUNNING_MIN_MIB} MiB" in memory


@pytest.mark.parametrize("folder", ["", "agent", "console"])
def test_all_project_instructions_use_the_same_entrypoint_and_safety_policy(folder):
    for name in ("AGENTS.md", "CLAUDE.md"):
        guide = (ROOT / folder / name).read_text()
        assert "PowerShell 7" in guide and "agent/deploy/publish_to_ecs.ps1" in guide
        assert "`-CheckConnection`、`-CheckOnly -Target auto`、`-Target auto`" in guide
        assert "禁止为满足内存门槛重启或停服" in guide
        assert "纯说明文档不触发自动切换" in guide
        assert "跳过定时写窗口" not in guide and "`-SkipHealthCheck`" not in guide


def test_operator_examples_and_non_runtime_files():
    book = (DEPLOY / "publish_to_ecs.md").read_text()
    assert "`-CheckOnly -Target auto -EmergencyUserAuthorizedScheduledWindowOverride`" in book
    assert "slot_check=unchanged" in book and "slot_failure" in book
    assert "纯说明文档不触发自动切换" in book
    assert "禁止为满足内存门槛重启或停服" in book
    assert "agent/docs/finance_module.md" in book
    for name in ("agent/docs/finance_module.md", "agent/deploy/slots/README.md", "console/AGENTS.md"):
        assert release_archive.is_reference_document(name)
    for name in ("agent/knowledge/a.md", "agent/prompts/a.md", "agent/tms_docs/a.md",
                 "agent/service_v2_plugins/sample/README.md", "shared/README.md",
                 "agent/deploy/slots/host.py", "console/static/delivery_draft_search.js"):
        assert not release_archive.is_reference_document(name)
    legacy = (DEPLOY / "cutover_legacy_tms.ps1").read_text()
    commands = [s for s in legacy.splitlines() if s and not s.startswith("#")]
    assert len(commands) == 1 and commands[0].startswith("throw ")


@pytest.mark.parametrize("scope", ["agent", "console", "shared"])
def test_read_only_budget_is_the_one_enforced(scope, monkeypatch, capsys):
    manager = Mock()
    manager.current.return_value = {}
    manager.check.side_effect = ReleaseBlocked("insufficient_memory")
    monkeypatch.setattr(cli, "memory_mib", lambda: 500)
    manager.journal.exists.return_value = False
    with pytest.raises(ReleaseBlocked, match="insufficient_memory"):
        cli.check(manager, scope)
    assert f"scope={scope} required_mib={host.START_MIB_BY_SCOPE[scope]}" in capsys.readouterr().out
    manager.check.assert_called_once_with(scope)


@pytest.mark.parametrize("scope", ["agent", "console", "shared"])
@pytest.mark.parametrize("emergency", [False, True])
def test_memory_veto_never_restarts_or_stops_a_service(tmp_path, scope, emergency):
    platform = Mock(spec=host.Host)
    platform.emergency = emergency
    platform.check_resources.side_effect = ReleaseBlocked("insufficient_memory")
    manager = Coordinator(tmp_path, platform)
    atomic_json(manager.registry, {
        name: dict(service=name, slot="A", sha="a" * 40, epoch=1) for name in ("agent", "console")
    })
    with pytest.raises(ReleaseBlocked, match="insufficient_memory"):
        manager.run("a" * 40, scope)
    platform.check_resources.assert_called_once_with(start=True, scope=scope)
    assert len(platform.method_calls) == 1 and not manager.journal.exists()


@pytest.mark.parametrize("flag,line,reason", [
    ("--check-scheduled-write-window", "scheduled_write_window=blocked reason=SCHEDULED_WRITE_WINDOW_ACTIVE count=3\n",
     "scheduled_write_window_active count=3"),
    ("--check-running-protected-writes", "protected_write_quiesce=blocked reason=PROTECTED_WRITE_RUNNING count=1",
     "protected_write_running count=1"),
    ("--check", "scheduled_write_window=blocked reason=SCHEDULED_WRITE_WINDOW_ACTIVE count=3", "host_operation_failed"),
    ("--check-scheduled-write-window", "scheduled_write_window=blocked reason=SCHEDULED_WRITE_WINDOW_ACTIVE count=0",
     "host_operation_failed"),
    ("--check-scheduled-write-window", "scheduled_write_window=blocked reason=SCHEDULED_WRITE_WINDOW_ACTIVE count=1\nextra",
     "host_operation_failed"),
    ("--check-running-protected-writes", "database diagnostic", "host_operation_failed"),
])
def test_remote_write_guard_reports_only_exact_known_vetoes(monkeypatch, flag, line, reason):
    platform = host.Host(None, None, None, False)
    platform.code = ROOT
    platform.python = "isolated"
    runner = Mock(side_effect=host.sp.CalledProcessError(1, ["simulated"], stderr=line))
    monkeypatch.setattr(host.sp, "run", runner)
    with pytest.raises(ReleaseBlocked) as error:
        platform._migration(flag)
    assert str(error.value) == reason
    runner.assert_called_once()
    assert runner.call_args.kwargs["stderr"] == (host.sp.DEVNULL if flag == "--check" else host.sp.PIPE)


def test_runtime_build_policy_and_reader_changes_force_the_shared_fingerprint():
    script = (DEPLOY / "publish_to_ecs.ps1").read_text()
    section = script.split("$sharedAgentPaths = @(", 1)[1].split(")", 1)[0]
    for name in ("runtime_policy.json", "runtime_identity.py", "runtime_build.py", "sqlite_runtime.py",
                 "launch.py", "host.py", "publish.sh"):
        assert f'"agent/deploy/slots/{name}"' in section
    assert "agent/deploy/slots/README.md" not in section
