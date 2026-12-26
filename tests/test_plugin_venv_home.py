"""A copied plugin interpreter must outlive the Agent venv that built it."""

import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.automation_plugins.errors import PluginExecutionError, PluginPackageError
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


@pytest.mark.parametrize("old", ["agent/.venv", ".boyi-venvs/runtime-deps-" + "b" * 64])
def test_retired_agent_home_runs_only_the_verified_copy_in_bubblewrap(tmp_path, old):
    sandbox, root, python = _installed(tmp_path)
    old_home = tmp_path / old / "bin"
    cfg = root / "venv/pyvenv.cfg"
    contents = f"home = {old_home}\ninclude-system-site-packages = false\n"
    cfg.write_text(contents)
    assert not old_home.exists()
    relative = python.relative_to(root).as_posix()
    assert sandbox.validate_environment(root, relative) == Path(sys.base_prefix)
    (root / "package/check.py").write_text(
        "import pathlib, sys\n"
        "assert sys.prefix == '/plugin/venv'\n"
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
    "agent/.venv/bin\nhome = ", "agent/.venv/bin\nhome = /other",
])
def test_unrecognized_or_ambiguous_homes_are_not_trusted(tmp_path, home):
    sandbox, root, _ = _installed(tmp_path)
    (root / "venv/pyvenv.cfg").write_text(f"home = {tmp_path}/{home}\n")
    with pytest.raises(PluginExecutionError, match="base prefix"):
        sandbox.validate_environment(root, "venv/bin/python")
