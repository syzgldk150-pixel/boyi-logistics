"""OS-level sandbox launchers for untrusted signed Python actions."""

from __future__ import annotations

import asyncio
import os
import re
import signal
import subprocess
import sys
import sysconfig
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Mapping

from agent.automation_plugins.errors import PluginExecutionError
from agent.automation_plugins.sdk import PLUGIN_SDK_SOURCE
from agent.automation_plugins.storage import validate_regular_plugin_file
from shared.async_work import drain_thread


_DEFAULT_PRLIMIT_PATH = Path("/usr/bin/prlimit")
_PROC_ROOT = Path("/proc")
_PLUGIN_NPROC_HEADROOM = 64
_PREFLIGHT_SINGLE_SECONDS = 5
_PREFLIGHT_TOTAL_SECONDS = 45
_MANAGED_RUNTIME = re.compile(r"runtime-deps-(?:[0-9a-f]{64}|v2-[0-9a-f]{64}-[0-9a-f]{32})")
_RESOURCE_LIMIT_OPTIONS = (
    "--as=1073741824:1073741824",
    "--cpu=300:300",
    "--fsize=16777216:16777216",
    "--nofile=128:128",
)


def _sandbox_environment() -> dict[str, str]:
    return {"PATH": os.defpath, "LANG": os.environ.get("LANG", "C.UTF-8")}


def _kill_probe_group(pid: int) -> None:
    # Probe processes always own their session, and bwrap uses --die-with-parent.
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _remaining_seconds(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise PluginExecutionError("sandbox interpreter preflight timed out", code="PLUGIN_INTERPRETER_TIMEOUT")
    return remaining


def _current_real_uid_task_count(proc_root: Path = _PROC_ROOT) -> int:
    """Count every task currently charged to this process's real UID."""

    try:
        real_uid = os.getuid()
        process_dirs = sorted(
            (
                entry
                for entry in proc_root.iterdir()
                if entry.name.isascii() and entry.name.isdecimal()
            ),
            key=lambda entry: int(entry.name),
        )
        current_pid = str(os.getpid())
        current_process_seen = False
        task_count = 0
        for process_dir in process_dirs:
            try:
                status = (process_dir / "status").read_bytes()
            except (FileNotFoundError, ProcessLookupError):
                # Linux may report ENOENT or ESRCH if a process exits after
                # enumeration. Neither represents a live task to count. Other
                # access and parsing errors remain fail closed below.
                continue
            fields: dict[bytes, list[bytes]] = {}
            for line in status.splitlines():
                key, separator, value = line.partition(b":")
                if separator and key in {b"Uid", b"Threads"}:
                    if key in fields:
                        raise ValueError("duplicate process status field")
                    fields[key] = value.split()
            uid_fields = fields.get(b"Uid")
            if (
                uid_fields is None
                or len(uid_fields) != 4
                or any(not value.isdigit() for value in uid_fields)
            ):
                raise ValueError("process real UID is unavailable")
            if int(uid_fields[0]) != real_uid:
                continue
            thread_fields = fields.get(b"Threads")
            if (
                thread_fields is None
                or len(thread_fields) != 1
                or not thread_fields[0].isdigit()
            ):
                raise ValueError("process task count is unavailable")
            process_task_count = int(thread_fields[0])
            if process_task_count < 1:
                raise ValueError("process task count is invalid")
            task_count += process_task_count
            if process_dir.name == current_pid:
                current_process_seen = True
        if not current_process_seen or task_count < 1:
            raise ValueError("current process is absent from /proc")
        return task_count
    except (AttributeError, OSError, ValueError) as exc:
        raise PluginExecutionError(
            "sandbox process limit baseline is unavailable",
            code="PLUGIN_SANDBOX_NPROC_BASELINE_UNAVAILABLE",
        ) from exc


@dataclass(frozen=True)
class SandboxCanaryResult:
    """Cached, payload-free proof that the production sandbox is executable."""

    healthy: bool
    code: str
    checked_at: datetime


class FailClosedPluginSandbox:
    async def launch(self, **_: object) -> object:
        raise PluginExecutionError(
            "uploaded Python plugins require an OS-level sandbox",
            code="PLUGIN_SANDBOX_UNAVAILABLE",
        )


class BubblewrapPluginSandbox:
    """Linux namespace sandbox with no home/Agent mount and no network."""

    def __init__(
        self,
        executable: Path | str,
        *,
        trusted_base_prefix: Path | str | None = None,
        trusted_runtime_prefix: Path | str | None = None,
        prlimit_path: Path | str = _DEFAULT_PRLIMIT_PATH,
    ) -> None:
        target = Path(executable)
        if not target.is_absolute() or target.is_symlink() or not target.is_file():
            raise ValueError("bubblewrap executable must be one explicit regular file")
        self._executable = target.resolve()
        limiter = Path(prlimit_path)
        if (
            not limiter.is_absolute()
            or limiter.is_symlink()
            or not limiter.is_file()
        ):
            raise ValueError("prlimit executable must be one explicit regular file")
        self._prlimit = limiter.resolve()
        raw_prefix = Path(trusted_base_prefix) if trusted_base_prefix is not None else Path(sys.base_prefix)
        if (
            not raw_prefix.is_absolute()
            or raw_prefix == Path("/")
            or raw_prefix.is_symlink()
            or not raw_prefix.is_dir()
            or raw_prefix.resolve() != raw_prefix
        ):
            raise ValueError("trusted CPython base prefix must be one safe explicit directory")
        self._trusted_base_prefix = raw_prefix
        raw_runtime_prefix = (
            Path(trusted_runtime_prefix)
            if trusted_runtime_prefix is not None
            else (raw_prefix if trusted_base_prefix is not None else Path(sys.prefix))
        )
        resolved_runtime_prefix = raw_runtime_prefix.resolve()
        if (
            not raw_runtime_prefix.is_absolute()
            or resolved_runtime_prefix == Path("/")
            or not raw_runtime_prefix.is_dir()
            or not resolved_runtime_prefix.is_dir()
        ):
            raise ValueError("trusted Agent runtime prefix must be one safe explicit directory")
        self._trusted_runtime_prefix = resolved_runtime_prefix
        self._canary_result: SandboxCanaryResult | None = None

    @staticmethod
    def _relative(value: str, label: str) -> PurePosixPath:
        path = PurePosixPath(value)
        if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
            raise PluginExecutionError(f"sandbox {label} path is unsafe")
        return path

    def _legacy_home(self, home: Path) -> bool:
        # Historical homes are labels only. Never follow, mount or execute an
        # old Agent environment, which may already have been retired.
        runtime = self._trusted_runtime_prefix
        managed = runtime.parent
        if managed.name != ".boyi-venvs" or not _MANAGED_RUNTIME.fullmatch(runtime.name):
            return False
        return home == managed.parent / "agent" / ".venv" / "bin" or (
            home.name == "bin"
            and home.parent.parent == managed
            and _MANAGED_RUNTIME.fullmatch(home.parent.name) is not None
        )

    def _matches_base_interpreter(self, python: Path) -> bool:
        trusted = self._canary_python()
        if python.is_symlink() or not python.is_file() or python.stat().st_size != trusted.stat().st_size:
            return False
        with python.open("rb") as installed, trusted.open("rb") as base:
            while chunk := base.read(256 * 1024):
                if installed.read(len(chunk)) != chunk:
                    return False
            return not installed.read(1)

    def _identity(self, root: Path, relative: str) -> tuple[tuple[int, ...], ...]:
        """Bind one proof to a canonical installation, its config and both executable files."""
        try:
            if (relative != "venv/bin/python" or not root.is_absolute() or root.resolve(strict=True) != root
                    or root == Path("/") or not root.is_dir()):
                raise PluginExecutionError("sandbox plugin interpreter path is unsafe")
            python = root / relative
            venv = root / "venv"
            if (venv.is_symlink() or not venv.is_dir() or python.parent.is_symlink() or not python.parent.is_dir()
                    or os.path.lexists(python.parent / "pyvenv.cfg")):
                raise PluginExecutionError("sandbox virtual environment path is unsafe")
            program = validate_regular_plugin_file(python)
            config = validate_regular_plugin_file(venv / "pyvenv.cfg")
            if not os.access(python, os.X_OK) or config.st_size > 65536:
                raise PluginExecutionError("sandbox virtual environment is not executable")
            return tuple(
                (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_ctime_ns, s.st_mtime_ns)
                for s in (root.stat(), venv.stat(), python.parent.stat(), program, config, self._canary_python().stat())
            )
        except PluginExecutionError:
            raise
        except (OSError, ValueError, RuntimeError):
            raise PluginExecutionError("sandbox virtual environment is missing or unsafe") from None

    def validate_environment(self, install_root: Path, python_relative: str) -> Path:
        """Use the same immutable private copy at candidate warmup and execution."""
        identity = self._identity(install_root, python_relative)
        config = install_root / "venv/pyvenv.cfg"
        fields: dict[str, list[str]] = {}
        try:
            for line in config.read_text(encoding="utf-8").splitlines():
                key, separator, value = line.partition("=")
                if separator:
                    fields.setdefault(key.strip().lower(), []).append(value.strip())
            homes = fields.get("home", [])
            versions = fields.get("version", [])
            if (len(homes) != 1 or not homes[0] or "\x00" in homes[0]
                    or fields.get("include-system-site-packages") != ["false"]
                    or versions and (len(versions) != 1 or not re.fullmatch(
                        rf"{sys.version_info.major}\.{sys.version_info.minor}\.[0-9]+", versions[0]))):
                raise ValueError
            # Never resolve or inspect historical home labels on the host.
            home = Path(homes[0])
            if str(home) != homes[0]:
                raise ValueError
            if home in {self._trusted_runtime_prefix / "bin", self._trusted_base_prefix / "bin"}:
                if not home.is_dir() or home.is_symlink():
                    raise ValueError
            elif not self._legacy_home(home):
                raise ValueError
            if (not self._matches_base_interpreter(install_root / python_relative)
                    or self._identity(install_root, python_relative) != identity):
                raise ValueError
        except (OSError, ValueError):
            raise PluginExecutionError("sandbox virtual environment base prefix is invalid") from None
        return self._trusted_base_prefix

    @staticmethod
    def _covered_by_system_bind(path: Path, system_roots: tuple[Path, ...]) -> bool:
        return any(path == root or root in path.parents for root in system_roots)

    def _limited_command(self, bubblewrap_arguments: list[str]) -> list[str]:
        """Apply hard limits; prlimit execs bwrap so its process group is preserved."""

        # RLIMIT_NPROC is charged to the host real UID, so this sandbox gets a
        # 64-task budget on top of the UID's live baseline.
        nproc_limit = _current_real_uid_task_count() + _PLUGIN_NPROC_HEADROOM
        return [
            str(self._prlimit),
            _RESOURCE_LIMIT_OPTIONS[0],
            f"--nproc={nproc_limit}:{nproc_limit}",
            *_RESOURCE_LIMIT_OPTIONS[1:],
            "--",
            str(self._executable),
            *bubblewrap_arguments,
        ]

    @property
    def canary_result(self) -> SandboxCanaryResult | None:
        return self._canary_result

    def _canary_python(self) -> Path:
        candidates = (
            self._trusted_base_prefix / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}",
            self._trusted_base_prefix / "bin" / "python",
            self._trusted_base_prefix / "bin" / "python3",
        )
        for candidate in candidates:
            if not candidate.parent.is_symlink() and not candidate.is_symlink() and candidate.is_file():
                return candidate
        raise PluginExecutionError(
            "sandbox canary Python is unavailable",
            code="PLUGIN_SANDBOX_CANARY_PYTHON_UNAVAILABLE",
        )

    async def startup_canary(self) -> SandboxCanaryResult:
        """Launch one isolated, credential-free interpreter and cache the result.

        The payload imports standard library modules and compiles the exact
        broker SDK source, but never creates a broker request or accesses a
        project, account, resource, or network.
        """

        if self._canary_result is not None:
            return self._canary_result
        checked_at = datetime.now(timezone.utc)
        try:
            python = self._canary_python()
            bubblewrap_arguments = self._namespace_arguments()
            payload = (
                "import json, pathlib\n"
                f"sdk_source = {PLUGIN_SDK_SOURCE!r}\n"
                "namespace = {}\n"
                "exec(compile(sdk_source, '<boyi-plugin-sdk>', 'exec'), namespace)\n"
                "assert callable(namespace['broker_call'])\n"
                "print(json.dumps({'ok': True}, sort_keys=True))\n"
            )
            bubblewrap_arguments.extend(
                (
                    "--chdir",
                    "/tmp",
                    "--setenv",
                    "PATH",
                    "/usr/bin:/bin",
                    "--setenv",
                    "HOME",
                    "/tmp",
                    "--setenv",
                    "TMPDIR",
                    "/tmp",
                    str(python),
                    "-I",
                    "-c",
                    payload,
                )
            )
            command = self._limited_command(bubblewrap_arguments)
            proc = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=None,
                env=_sandbox_environment(),
                start_new_session=True,
            )
            try:
                stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=15)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                _kill_probe_group(proc.pid)
                await proc.wait()
                raise
            if proc.returncode != 0 or stdout.strip() != b'{"ok": true}':
                raise PluginExecutionError(
                    "sandbox canary did not complete",
                    code="PLUGIN_SANDBOX_CANARY_FAILED",
                )
            result = SandboxCanaryResult(True, "OK", checked_at)
        except PluginExecutionError as exc:
            result = SandboxCanaryResult(False, exc.code or "PLUGIN_SANDBOX_CANARY_FAILED", checked_at)
        except (OSError, asyncio.TimeoutError):
            result = SandboxCanaryResult(False, "PLUGIN_SANDBOX_CANARY_FAILED", checked_at)
        self._canary_result = result
        return result

    def _namespace_arguments(self) -> list[str]:
        args = ["--die-with-parent", "--new-session", "--unshare-all", "--proc", "/proc",
                "--dev", "/dev", "--tmpfs", "/tmp"]
        roots = tuple(Path(p) for p in ("/usr", "/bin", "/lib", "/lib64") if Path(p).exists())
        if not self._covered_by_system_bind(self._trusted_base_prefix, roots):
            roots += (self._trusted_base_prefix,)
        for path in roots:
            args.extend(("--ro-bind", str(path), str(path)))
        return args

    def _plugin_command(
        self, root: Path, python_relative: str, arguments: list[str], *,
        environment: Mapping[str, str], broker_socket_path: Path | None, cwd: str,
    ) -> list[str]:
        args = self._namespace_arguments()
        args.extend(("--ro-bind", str(root), "/plugin", "--chdir", cwd))
        # The Agent venv in a historical pyvenv.cfg is deliberately absent.
        safe = dict(environment)
        safe.update(PATH="/usr/bin:/bin", PYTHONHOME=str(self._trusted_base_prefix), HOME="/tmp", TMPDIR="/tmp")
        if broker_socket_path is not None:
            socket_path = broker_socket_path.resolve()
            if socket_path.is_symlink() or not socket_path.exists() or not socket_path.parent.is_dir():
                raise PluginExecutionError("core broker socket is missing or unsafe")
            args.extend(("--ro-bind", str(socket_path.parent), "/run/boyi-plugin-broker"))
            safe["BOYI_PLUGIN_BROKER_ENDPOINT"] = f"unix:///run/boyi-plugin-broker/{broker_socket_path.name}"
        for key, value in sorted(safe.items()):
            args.extend(("--setenv", key, value))
        args.extend((f"/plugin/{python_relative}", *arguments))
        return self._limited_command(args)

    def _probe_interpreter(self, root: Path, relative: str, deadline: float) -> None:
        # -I would ignore the production PYTHONHOME. Start in an empty tmpfs,
        # with site disabled so neither .pth nor sitecustomize can execute.
        abi = sysconfig.get_config_var("SOABI")
        if not abi:
            raise PluginExecutionError("sandbox interpreter ABI is unavailable")
        payload = (
            "import sys\n"
            "assert sys.flags.no_site and sys.flags.no_user_site and sys.dont_write_bytecode\n"
            "assert sys.executable == '/plugin/venv/bin/python'\n"
            f"assert sys.base_prefix == {str(self._trusted_base_prefix)!r}\n"
            f"assert sys.version_info[:3] == {sys.version_info[:3]!r}\n"
            "assert not any(p.startswith('/plugin') or p.endswith('site-packages') for p in sys.path)\n"
            "import sysconfig\n"
            f"assert sysconfig.get_config_var('SOABI') == {abi!r}\n"
            "print('interpreter-ready')\n"
        )
        command = self._plugin_command(
            root, relative, ["-S", "-s", "-B", "-c", payload], environment={}, broker_socket_path=None, cwd="/tmp",
        )
        _remaining_seconds(deadline)
        try:
            with subprocess.Popen(
                command, start_new_session=True, env=_sandbox_environment(),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            ) as child:
                try:
                    output, _ = child.communicate(timeout=_remaining_seconds(deadline))
                finally:
                    if child.returncode is None:
                        _kill_probe_group(child.pid)
                        child.wait()
                if child.returncode or output != b"interpreter-ready\n":
                    raise PluginExecutionError("sandbox interpreter probe failed", code="PLUGIN_INTERPRETER_PROBE_FAILED")
        except subprocess.TimeoutExpired:
            raise PluginExecutionError("sandbox interpreter probe timed out", code="PLUGIN_INTERPRETER_TIMEOUT") from None
        except OSError:
            raise PluginExecutionError("sandbox interpreter probe failed", code="PLUGIN_INTERPRETER_PROBE_FAILED") from None

    def preflight_environments(self, environments: Iterable[tuple[Path, str]]) -> None:
        """One child at a time, no previous-round cache, no database snapshot."""
        deadline = time.monotonic() + _PREFLIGHT_TOTAL_SECONDS
        verified = {}
        for pair in environments:
            _remaining_seconds(deadline)
            identity = self._identity(*pair)
            if pair in verified:
                if identity != verified[pair]:
                    raise PluginExecutionError("sandbox interpreter changed during preflight")
                continue
            single_deadline = min(deadline, time.monotonic() + _PREFLIGHT_SINGLE_SECONDS)
            self.validate_environment(*pair)
            _remaining_seconds(single_deadline)
            self._probe_interpreter(*pair, single_deadline)
            _remaining_seconds(single_deadline)
            verified[pair] = identity
        for pair, identity in verified.items():
            _remaining_seconds(deadline)
            if self._identity(*pair) != identity:
                raise PluginExecutionError("sandbox interpreter changed during preflight")
        _remaining_seconds(deadline)

    async def launch(
        self,
        *,
        install_root: Path,
        python_relative: str,
        entrypoint_relative: str,
        environment: Mapping[str, str],
        broker_socket_path: Path | None,
    ) -> asyncio.subprocess.Process:
        await drain_thread(self.validate_environment, install_root, python_relative)
        entrypoint = self._relative(entrypoint_relative, "entrypoint")
        command = self._plugin_command(
            install_root, python_relative, [f"/plugin/package/{entrypoint.as_posix()}"],
            environment=environment, broker_socket_path=broker_socket_path, cwd="/plugin",
        )
        return await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=None,
            env=_sandbox_environment(),
            # Python must create the outer bwrap process group. Bubblewrap's
            # internal --new-session does not protect the Agent process group
            # from ExecutionRouter cancellation via killpg().
            start_new_session=True,
        )
