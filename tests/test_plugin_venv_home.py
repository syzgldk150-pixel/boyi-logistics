"""A copied plugin interpreter must outlive the Agent venv that built it."""

import asyncio
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.automation_plugins.errors import PluginExecutionError, PluginPackageError
from agent.automation_plugins import sandbox as sandbox_module
from agent.automation_plugins.sandbox import BubblewrapPluginSandbox
from agent.automation_plugins.storage import LockedVirtualEnvironmentBuilder


pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or sys.version_info[:2] != (3, 10),
    reason="production plugin runtime requires Linux CPython 3.10",
)


def test_plugin_home_survives_agent_environment_retirement(tmp_path, monkeypatch):
    alias = tmp_path / "old-agent" / "bin" / "python"
    alias.parent.mkdir(parents=True)
    alias.symlink_to(Path(sys.executable).resolve())
    monkeypatch.setattr(sys, "_base_executable", str(alias))
    root = tmp_path / "plugin"
    (root / "package").mkdir(parents=True)
    python = LockedVirtualEnvironmentBuilder().build(root, SimpleNamespace(runtime={}))
    alias.unlink()
    alias.parent.rmdir()
    config = (root / "venv" / "pyvenv.cfg").read_text(encoding="utf-8").splitlines()
    assert [line for line in config if line.startswith("home = ")] == [f"home = {sys.base_prefix}/bin"]
    assert "include-system-site-packages = false" in config
    assert python == root / "venv" / "bin" / "python"
    result = subprocess.run(
        [str(python), "-I", "-B", "-c", "import sys; print(sys.base_prefix); print(sys.prefix)"],
        check=True, capture_output=True, text=True, timeout=10,
    )
    assert result.stdout.splitlines() == [sys.base_prefix, str(root / "venv")]


def test_plugin_builder_rejects_unsafe_base_home(tmp_path, monkeypatch):
    base = tmp_path / "base"
    base.mkdir()
    (base / "bin").symlink_to(Path(sys.base_prefix) / "bin", target_is_directory=True)
    monkeypatch.setattr(sys, "base_prefix", str(base))
    (tmp_path / "package").mkdir()
    with pytest.raises(PluginPackageError, match="base directory is unsafe"):
        LockedVirtualEnvironmentBuilder().build(tmp_path, SimpleNamespace(runtime={}))


def _installed(tmp_path):
    runtime = tmp_path / ".boyi-venvs" / ("runtime-deps-" + "a" * 64)
    (runtime / "bin").mkdir(parents=True)
    root = tmp_path / "plugin"
    (root / "package").mkdir(parents=True)
    python = LockedVirtualEnvironmentBuilder().build(root, SimpleNamespace(runtime={}))
    sandbox = BubblewrapPluginSandbox("/usr/bin/bwrap", trusted_runtime_prefix=runtime)
    return sandbox, root, python


@pytest.mark.parametrize("old", [
    "agent/.venv", ".boyi-venvs/runtime-deps-" + "b" * 64,
    ".boyi-venvs/runtime-deps-v2-" + "c" * 64 + "-" + "1" * 32,
])
def test_retired_agent_home_runs_only_the_verified_copy_in_bubblewrap(tmp_path, old):
    sandbox, root, python = _installed(tmp_path)
    old_home = tmp_path / old / "bin"
    cfg = root / "venv/pyvenv.cfg"
    contents = f"home = {old_home}\ninclude-system-site-packages = false\n"
    cfg.write_text(contents)
    assert not old_home.exists()
    relative = python.relative_to(root).as_posix()
    assert sandbox.validate_environment(root, relative) == Path(sys.base_prefix)
    sandbox.preflight_environments([(root, relative)])
    (root / "package/check.py").write_text(
        "import pathlib, sys\n"
        "assert sys.prefix == '/plugin/venv'\n"
        f"assert sys.base_prefix == {sys.base_prefix!r}\n"
        "assert sys.path[0] == '/plugin/package'\n"
        "assert '/plugin/venv/lib/python3.10/site-packages' in sys.path\n"
        "assert all(p.startswith('/plugin/venv/') for p in sys.path if p.endswith('site-packages'))\n"
        f"assert not pathlib.Path({str(tmp_path)!r}).exists()\n"
        "print('ok')\n"
    )

    async def run():
        proc = await sandbox.launch(
            install_root=root, python_relative=relative, entrypoint_relative="check.py",
            environment={}, broker_socket_path=None,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
        assert proc.returncode == 0, stderr
        assert stdout.strip() == b"ok"

    asyncio.run(run())
    assert cfg.read_text() == contents
    with python.open("r+b") as stream:
        stream.write(b"!")
    with pytest.raises(PluginExecutionError, match="base prefix"):
        sandbox.validate_environment(root, relative)


@pytest.mark.parametrize("home", [
    "other/bin", ".boyi-venvs/runtime-deps-bad/bin", "agent/.venv/../.venv/bin",
    ".boyi-venvs/runtime-deps-v2-" + "a" * 64 + "-" + "b" * 31 + "/bin",
    "agent/.venv/bin\nhome = ", "agent/.venv/bin\nhome = /other",
])
def test_unrecognized_or_ambiguous_homes_are_not_trusted(tmp_path, home):
    sandbox, root, _ = _installed(tmp_path)
    (root / "venv/pyvenv.cfg").write_text(f"home = {tmp_path}/{home}\n")
    with pytest.raises(PluginExecutionError, match="base prefix"):
        sandbox.validate_environment(root, "venv/bin/python")


def test_unexecutable_copy_is_rejected_before_launch(tmp_path):
    sandbox, root, python = _installed(tmp_path)
    python.chmod(0o444)
    with pytest.raises(PluginExecutionError):
        sandbox.validate_environment(root, "venv/bin/python")


@pytest.mark.parametrize("failure", [
    "current-byte", "base-byte", "hardlink", "symlink", "linked-config", "linked-bin", "shadow-config",
    "system-site", "duplicate-flag", "missing-flag", "version", "duplicate-home", "alias", "escape",
])
def test_candidate_and_launch_share_interpreter_rejections(tmp_path, failure):
    sandbox, root, python = _installed(tmp_path)
    cfg = root / "venv/pyvenv.cfg"
    relative = "venv/bin/python"
    if failure.endswith("-byte"):
        if failure == "current-byte":
            current = tmp_path / ".boyi-venvs" / ("runtime-deps-" + "a" * 64)
            cfg.write_text(f"home = {current}/bin\ninclude-system-site-packages = false\n")
        with python.open("r+b") as stream:
            stream.write(b"!")
    elif failure == "hardlink":
        os.link(python, tmp_path / "other")
    elif failure == "symlink":
        python.unlink()
        python.symlink_to(Path(sys.executable).resolve())
    elif failure == "linked-config":
        os.link(cfg, tmp_path / "other")
    elif failure == "linked-bin":
        python.parent.rename(root / "other")
        python.parent.symlink_to(root / "other")
    elif failure == "shadow-config":
        shutil.copyfile(cfg, python.parent / "pyvenv.cfg")
    elif failure == "system-site":
        cfg.write_text(cfg.read_text().replace("false", "true"))
    elif failure == "duplicate-flag":
        cfg.write_text(cfg.read_text() + "include-system-site-packages = false\n")
    elif failure == "missing-flag":
        cfg.write_text(f"home = {sys.base_prefix}/bin\n")
    elif failure == "version":
        cfg.write_text(f"home = {sys.base_prefix}/bin\ninclude-system-site-packages = false\nversion = 3.11.0\n")
    elif failure == "duplicate-home":
        cfg.write_text(cfg.read_text() + f"HOME = {sys.base_prefix}/bin\n")
    else:
        relative = "venv//bin/python" if failure == "alias" else "../venv/bin/python"
    with pytest.raises(PluginExecutionError):
        sandbox.preflight_environments([(root, relative)])
    with pytest.raises(PluginExecutionError):
        asyncio.run(sandbox.launch(install_root=root, python_relative=relative, entrypoint_relative="never.py",
                                   environment={}, broker_socket_path=None))


def test_real_probe_runs_no_plugin_hooks_and_deduplicates_only_inside_round(tmp_path, monkeypatch):
    sandbox, root, python = _installed(tmp_path)
    site = root / "venv/lib/python3.10/site-packages"
    # Any import from the current directory, a venv hook, or the package is a failure.
    bomb = "import os; os._exit(71)\n"
    (site / "first.pth").write_text(bomb)
    (site / "sitecustomize.py").write_text(bomb)
    (root / "sysconfig.py").write_text(bomb)
    (root / "package/main.py").write_text(bomb)
    monkeypatch.setenv("PYTHONPATH", str(root))
    monkeypatch.setenv("BOYI_PLUGIN_EXECUTION_CAPABILITY", "must-not-pass")
    monkeypatch.setenv("BOYI_PLUGIN_BROKER_ENDPOINT", "must-not-pass")
    original = subprocess.Popen
    commands = []

    def spawn(args, **kwargs):
        commands.append(args)
        assert kwargs["start_new_session"] is True
        assert set(kwargs["env"]) == {"PATH", "LANG"}
        assert args[0] == "/usr/bin/prlimit" and "/usr/bin/bwrap" in args
        assert "--unshare-all" in args and "--share-net" not in args
        assert "--bind" not in args and "/run/boyi-plugin-broker" not in args
        assert not any("BOYI_" in arg or "main.py" in arg or "must-not-pass" in arg for arg in args)
        assert "/plugin/venv/bin/python" in args and "-S" in args and "-I" not in args
        assert args[args.index("PYTHONHOME") + 1] == sys.base_prefix
        # Observe the real child without granting it a network or broker. The
        # hooks and entrypoint above would also terminate the process on use.
        instrument = (
            "import sys\n"
            "calls = dict(network=0, broker=0, business=0)\n"
            "def audit(name, args):\n"
            "    if name.startswith('socket.'): calls['network'] += 1\n"
            "    if name == 'socket.connect' and 'broker' in str(args[1]): calls['broker'] += 1\n"
            "    if name == 'exec' and args[0].co_filename.startswith('/plugin/'): calls['business'] += 1\n"
            "sys.addaudithook(audit)\n"
        )
        payload = instrument + args[-1] + "\nassert calls == dict(network=0, broker=0, business=0)\n"
        return original([*args[:-1], payload], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", spawn)
    pair = root, "venv/bin/python"
    before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*")}
    sandbox.preflight_environments([pair, pair])
    assert len(commands) == 1
    sandbox.preflight_environments([pair])
    assert len(commands) == 2
    assert before == {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*")}
    python.chmod(0o444)
    with pytest.raises(PluginExecutionError):
        sandbox.preflight_environments([pair])
    assert len(commands) == 2


def test_probe_rejects_mismatched_abi_and_never_reports_child_output(tmp_path, monkeypatch):
    sandbox, root, _ = _installed(tmp_path)
    monkeypatch.setattr(sandbox_module.sysconfig, "get_config_var", lambda name: "different-abi")
    with pytest.raises(PluginExecutionError) as caught:
        sandbox.preflight_environments([(root, "venv/bin/python")])
    assert caught.value.code == "PLUGIN_INTERPRETER_PROBE_FAILED"
    assert "different-abi" not in str(caught.value)
    assert str(root) not in str(caught.value)


def test_timeout_kills_and_reaps_the_actual_sandbox_child(tmp_path, monkeypatch):
    sandbox, root, _ = _installed(tmp_path)
    original = subprocess.Popen
    launched = []

    def spawn(args, **kwargs):
        process = original([*args[:-1], "import time; time.sleep(30)"], **kwargs)
        launched.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(sandbox_module, "_PREFLIGHT_SINGLE_SECONDS", 0.25)
    start = time.monotonic()
    with pytest.raises(PluginExecutionError) as caught:
        sandbox.preflight_environments([(root, "venv/bin/python")])
    assert caught.value.code == "PLUGIN_INTERPRETER_TIMEOUT" and time.monotonic() - start < 5
    assert len(launched) == 1 and launched[0].returncode is not None
    with pytest.raises(ChildProcessError):
        os.waitpid(launched[0].pid, os.WNOHANG)


@pytest.mark.parametrize("changed", ["venv/pyvenv.cfg", "venv/bin/python"])
def test_identity_replaced_during_a_round_invalidates_success(tmp_path, monkeypatch, changed):
    sandbox, root, _ = _installed(tmp_path)
    pair = root, "venv/bin/python"
    calls = []

    def replace_after_probe(*args):
        calls.append(args)
        original = root / changed
        replacement = tmp_path / "different-inode"
        shutil.copy2(original, replacement)
        replacement.replace(original)

    monkeypatch.setattr(sandbox, "_probe_interpreter", replace_after_probe)
    with pytest.raises(PluginExecutionError, match="changed"):
        sandbox.preflight_environments([pair, pair])
    assert len(calls) == 1


def test_batch_deadline_caps_single_probe_and_prevents_further_starts(tmp_path, monkeypatch):
    sandbox, root, _ = _installed(tmp_path)
    _, second, _ = _installed(tmp_path / "second")
    clock = SimpleNamespace(now=10.0)
    calls = []

    def probe(install, relative, deadline):
        calls.append((install, relative, deadline))
        clock.now = deadline

    monkeypatch.setattr(sandbox_module, "_PREFLIGHT_TOTAL_SECONDS", 2)
    monkeypatch.setattr(sandbox_module, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(sandbox, "_probe_interpreter", probe)
    with pytest.raises(PluginExecutionError) as caught:
        sandbox.preflight_environments([(path, "venv/bin/python") for path in (root, second)])
    assert caught.value.code == "PLUGIN_INTERPRETER_TIMEOUT"
    assert calls == [(root, "venv/bin/python", 12.0)]


def test_missing_trusted_base_must_not_fall_back_to_running_agent(tmp_path):
    _, root, _ = _installed(tmp_path)
    base = tmp_path / "empty-base"
    (base / "bin").mkdir(parents=True)
    (root / "venv/pyvenv.cfg").write_text(f"home = {base}/bin\ninclude-system-site-packages = false\n")
    sandbox = BubblewrapPluginSandbox("/usr/bin/bwrap", trusted_base_prefix=base)
    with pytest.raises(PluginExecutionError):
        sandbox.validate_environment(root, "venv/bin/python")


@pytest.mark.parametrize("failure", [asyncio.TimeoutError, asyncio.CancelledError])
def test_base_canary_reaps_child_on_timeout_or_cancellation(tmp_path, monkeypatch, failure):
    sandbox, _, _ = _installed(tmp_path)
    events = []

    class Child:
        pid = 321

        async def communicate(self):
            raise failure

        async def wait(self):
            events.append("waited")

    async def start(*args, **kwargs):
        assert kwargs["start_new_session"]
        return Child()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    monkeypatch.setattr(sandbox_module, "_kill_probe_group", lambda pid: events.append(pid))
    if failure is asyncio.TimeoutError:
        assert not asyncio.run(sandbox.startup_canary()).healthy
    else:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(sandbox.startup_canary())
    assert events == [Child.pid, "waited"]


@pytest.mark.parametrize("old", ["agent/.venv", ".boyi-venvs/runtime-deps-" + "b" * 64])
def test_v2_runtime_can_verify_a_historical_home_without_following_it(tmp_path, old):
    _, root, python = _installed(tmp_path)
    managed = tmp_path / ".boyi-venvs" / ("runtime-deps-v2-" + "c" * 64 + "-" + "1" * 32)
    managed.mkdir()
    sandbox = BubblewrapPluginSandbox("/usr/bin/bwrap", trusted_runtime_prefix=managed)
    old_home = tmp_path / old / "bin"
    cfg = root / "venv/pyvenv.cfg"
    cfg.write_text(f"home = {old_home}\ninclude-system-site-packages = false\n")
    before = cfg.read_bytes()
    relative = python.relative_to(root).as_posix()
    assert sandbox.validate_environment(root, relative) == Path(sys.base_prefix)
    sandbox.preflight_environments([(root, relative)])
    assert not old_home.exists() and cfg.read_bytes() == before
