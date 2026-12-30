"""Prove runtime and restart references before a release cleanup or SQLite write."""
from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
import re
import stat
from typing import NamedTuple

from shared.release_slot import ReleaseBlocked
from .coordinator import identities, read_json, require_release_lock
from .gateway_bundle import archived_locks, legacy_unit_sha256, verify_bundle
from . import runtime_identity as runtime
from .host import require_unmounted, run


_PROC = Path("/proc")
_UNIT_DIR = Path("/etc/systemd/system")
_UNIT_UID = 0
_SERVICES = {
    "agent": "agent", "agent-green": "agent",
    "console": "console", "console-green": "console",
    "boyi-feishu-gateway": "feishu", "boyi-wechat-gateway": "wechat",
    "receipt-share": "console", "boyi-history-retention": "agent",
}
_INDEPENDENT = ("receipt-share", "boyi-feishu-gateway", "boyi-wechat-gateway")
_PROPERTIES = ("Id", "LoadState", "NeedDaemonReload", "ActiveState", "User",
               "WorkingDirectory", "MainPID", "ControlPID", "FragmentPath", "DropInPaths")


def _require(valid):
    if not valid:
        raise ReleaseBlocked("release_references_unverified")


def _root(home, path):
    """Return an exact managed root, never a parent or partial SHA match."""
    if not path.is_relative_to(home):
        return None
    parts = path.relative_to(home).parts
    _require(".." not in parts)
    if len(parts) < 2:
        return None
    area, name = parts[:2]
    if (area == ".boyi-venvs" or area == "releases" and re.fullmatch("[0-9a-f]{40}", name)
            or area == ".boyi-deploy" and name.startswith("release-")):
        return home / area / name
    if area == "gateways" and len(parts) >= 3 and name in ("feishu", "wechat"):
        return home / area / name / parts[2]
    return None


def _directory(path):
    _require(path.is_absolute() and path.resolve(strict=True) == path and path.is_dir())
    return path


def _venv(home, value):
    path = _directory(Path(value))
    _require(path.parent == home / ".boyi-venvs" and (path / "bin/python").is_file())
    return path


def _installed_unit(fields, expected):
    # Hash only the fixed, root-owned receiver file. Never query Environment
    # or ExecStart, follow unit links, or expose untrusted unit text.
    unit = _UNIT_DIR / fields["Id"]
    _require(fields["FragmentPath"] == str(unit) and not fields["DropInPaths"])
    info = unit.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_uid == _UNIT_UID and info.st_nlink == 1
             and not info.st_mode & 0o022 and 0 < info.st_size <= 16384 and unit.resolve(strict=True) == unit)
    with os.fdopen(os.open(unit, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        _require(os.path.samestat(info, os.fstat(stream.fileno())))
        data = stream.read(16385)
        final = unit.lstat()
        _require(os.path.samestat(info, final) and info.st_ctime_ns == final.st_ctime_ns
                 and len(data) == info.st_size and hashlib.sha256(data).hexdigest() == expected)


def _configured(home, refs):
    """Include prepared receivers, even before switching the live systemd unit."""
    bundles = {}
    base = home / "gateways"
    if base.exists() or base.is_symlink():
        for kind in _directory(base).iterdir():
            _require(kind.name in ("feishu", "wechat"))
            for package in _directory(kind).iterdir():
                _require(re.fullmatch("[a-f0-9]{40}", package.name))
                refs.add(_directory(package))
                meta = verify_bundle(package, home=home)
                _require(meta["kind"] == kind.name and meta["sha"] == package.name)
                refs.add(_venv(home, meta["venv"]))
                # Preserve the last local proof until a pinned prepare has
                # archived both locks. Static collection never repairs a bundle.
                source = home / "releases" / package.name
                if archived_locks(home, meta["locks"]) is None and os.path.lexists(source):
                    refs.add(_directory(source))
                bundles[package] = meta
    for name in ("agent", "console"):
        refs.add(_venv(home, (home / name / ".venv").resolve(strict=True)))
    # Only follow known deployment links. Never walk business storage or
    # configuration directories looking for Python environment references.
    for relative in ("agent", "console", "shared", ".boyi-maintenance/retention/current",
                     ".boyi-deploy/v3/launch.py", "agent/runtime", "agent/agent/state",
                     "agent/agent/tms_runtime/state", "agent/feishu/state",
                     "console/static", "console/runtime"):
        link = home / relative
        if link.is_symlink() and (root := _root(home, link.resolve(strict=True))):
            refs.add(root)
    return bundles


def _release_venv(home, tree, *, receiver=False):
    tree = _directory(tree)
    meta = read_json(tree / "release.json")
    path = _venv(home, meta["venv"])
    if receiver or runtime.V2_NAME.fullmatch(path.name) or "runtime" in meta or os.path.lexists(tree / runtime.POLICY):
        locks = runtime.lock_digests(tree, tree, home=home)
        runtime.check_binding(home, tree, meta, locks)
        runtime.environment(home, locks, candidate=path)
    return path


class _Service(NamedTuple):
    pid: int
    directory: Path | None
    venv: Path | None = None
    unit_sha256: str | None = None


def _services(home, refs, bundles, *, independent=False):
    # --all preserves empty DropInPaths. No process command lines or service environments.
    requested = _INDEPENDENT if independent else _SERVICES
    output = run("systemctl", "show", "--no-pager", "--all", "--property=" + ",".join(_PROPERTIES),
                 *(name + ".service" for name in requested), timeout=10)
    observed, active = {}, set()
    for block in output.split("\n\n"):
        lines = block.splitlines()
        fields = dict(line.split("=", 1) for line in lines)
        _require(len(lines) == len(_PROPERTIES) and fields.keys() == set(_PROPERTIES))
        name = fields["Id"].removesuffix(".service")
        _require(name in requested and name not in observed and fields["Id"] == name + ".service"
                 and fields["NeedDaemonReload"] == "no" and fields["ControlPID"] == "0")
        # Optional receivers can be absent only for an explicitly disabled
        # channel. This exception never applies to the write/retirement census.
        if independent and name != "receipt-share" and fields["LoadState"] == "not-found":
            _require(fields["ActiveState"] == "inactive" and fields["MainPID"] == "0"
                     and not any(fields[key] for key in ("User", "FragmentPath", "WorkingDirectory", "DropInPaths")))
            observed[name] = _Service(0, None)
            continue
        _require(fields["LoadState"] == "loaded" and fields["User"] == "boyce")
        pid = int(fields["MainPID"])
        _require((fields["ActiveState"], pid > 0) in (("active", True), ("inactive", False)) and pid >= 0)
        directory = _directory(Path(fields["WorkingDirectory"]))
        kind = _SERVICES[name]
        venv = digest = None
        if kind in ("feishu", "wechat"):
            package = directory.parent
            _require(directory.name == "agent" and re.fullmatch("[a-f0-9]{40}", package.name))
            if package.parent == home / "releases":
                venv = _release_venv(home, package, receiver=True)
                digest = legacy_unit_sha256(home, kind, package.name, venv)
                refs.update((package, venv))
            else:
                _require(package.parent == home / "gateways" / kind and package in bundles)
                venv = Path(bundles[package]["venv"])
                digest = bundles[package]["unit_sha256"]
            _installed_unit(fields, digest)
        else:
            _require(directory == home / kind)
        observed[name] = _Service(pid, directory, venv, digest)
        if pid:
            _require(pid not in active)
            active.add(pid)
    _require(observed.keys() == set(requested))
    return observed


def _start_ticks(process):
    fields = (process / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    return None if fields[0] in (b"Z", b"X") else int(fields[19])


def _identity(process):
    # Only the process state and kernel start ticks, never cmdline or environ.
    try:
        if process.stat().st_uid != os.geteuid():
            return None
        return _start_ticks(process)
    except (FileNotFoundError, ProcessLookupError):
        if process.exists():
            raise
        return None


class _SessionProcess(NamedTuple):
    pid: int
    start: int
    name: str
    parent: int
    uid: int
    group: str


def _session_process(pid):
    process = _PROC / str(pid)
    start = _start_ticks(process)
    _require(start is not None and start > 0)
    fields = {}
    for line in (process / "status").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in ("Name", "PPid", "Uid"):
            _require(key not in fields)
            fields[key] = value.strip()
    uid = process.stat().st_uid
    _require(fields["Uid"].split() == [str(uid)] * 4)
    groups = set()
    for line in (process / "cgroup").read_text().splitlines():
        index, controllers, path = line.split(":", 2)
        if (index == "0" and not controllers) or (index.isdecimal() and controllers == "name=systemd"):
            groups.add(path)
    _require(len(groups) == 1)
    return _SessionProcess(pid, start, fields["Name"], int(fields["PPid"]), uid, groups.pop())


def _verify_session_helper(process, start):
    # A nondumpable login helper can run as boyce with root-owned proc links.
    # Prove its exact ancestry against PID 1's service manager. This exception
    # applies only to this PID: every child is still scanned independently.
    uid = os.geteuid()
    link = (process / "cwd").lstat()
    _require(uid > 0 and link.st_uid == 0 and stat.S_ISLNK(link.st_mode))
    helper = _session_process(int(process.name))
    _require(helper.start == start and helper.uid == uid and helper.parent > 1)
    parent = _session_process(helper.parent)
    chain = [helper, parent]
    prefix = f"/user.slice/user-{uid}.slice"
    if helper.name == "(sd-pam)":
        service = f"user@{uid}.service"
        group = f"{prefix}/{service}"
        _require(parent.name == "systemd" and parent.uid == uid and parent.parent == 1
                 and helper.group == parent.group == group + "/init.scope")
    else:
        _require(helper.name == parent.name == "sshd" and parent.uid == 0 and parent.parent > 1
                 and helper.group == parent.group
                 and re.fullmatch(re.escape(prefix) + r"/session-[1-9][0-9]*\.scope", helper.group))
        service = "sshd.service"
        group = "/system.slice/sshd.service"
        master = _session_process(parent.parent)
        _require(master.name == "sshd" and master.uid == 0 and master.parent == 1 and master.group == group)
        chain.append(master)
    _require(all(child.start >= ancestor.start for child, ancestor in zip(chain, chain[1:])))
    result = run("systemctl", "show", "--no-pager", "--property=MainPID,ControlGroup", service, timeout=5)
    _require(sorted(result.splitlines()) == [f"ControlGroup={group}", f"MainPID={chain[-1].pid}"])
    _require(all(node == _session_process(node.pid) for node in reversed(chain)))
    _require((process / "cwd").lstat().st_uid == 0 and _identity(process) == start)


def _process_paths(process, prefix, executable):
    yield executable
    for fd in (process / "fd").iterdir():
        try:
            yield os.readlink(fd)
        except FileNotFoundError:
            # The process already closed this particular handle.
            continue
    # The Python interpreter can be a symlink to /usr/bin/python. Loaded
    # extension modules retain the actual venv path after closing their fds.
    with (process / "maps").open("rb") as source:
        for line in source:
            if prefix in line:
                yield os.fsdecode(line.rstrip(b"\n").split(None, 5)[5])


def _gateway_process(home, service, cwd, executable, paths):
    venv = service.venv
    _require(Path(executable) == (venv / "bin/python").resolve(strict=True))
    _require({p for p in paths if p.parent == home / ".boyi-venvs"} == {venv})
    if cwd != service.directory:
        # Only a validated standalone next start can still have an incumbent
        # in the old layout. Both must bind the same revision and environment.
        package = service.directory.parent
        _require(package.parent.parent == home / "gateways"
                 and cwd == home / "releases" / package.name / "agent")
        _require(_release_venv(home, _directory(cwd).parent, receiver=True) == venv)


def _processes(home, refs, services):
    active = {s.pid: (name, s) for name, s in services.items() if s.pid}
    prefix = os.fsencode(home) + b"/"
    own_process_seen = False
    for process in _PROC.iterdir():
        if not process.name.isdecimal():
            continue
        start = _identity(process)
        if start is None:
            continue
        pid = int(process.name)
        try:
            try:
                cwd = Path(os.readlink(process / "cwd"))
            except PermissionError as exc:
                _require(exc.errno in (errno.EACCES, errno.EPERM) and pid not in active and pid != os.getpid())
                _verify_session_helper(process, start)
                continue
            root = _root(home, cwd)
            if root:
                refs.add(root)
            executable = os.readlink(process / "exe")
            paths = set()
            for value in _process_paths(process, prefix, executable):
                if value.startswith("/") and (used := _root(home, Path(value.removesuffix(" (deleted)")))):
                    paths.add(used)
            refs.update(paths)
            if pid in active:
                name, service = active[pid]
                if name in ("agent", "agent-green", "console", "console-green"):
                    # Slot launcher chdirs into its own code tree before exec.
                    _require(root and root.parent == home / "releases")
                    _require(cwd == (root / "agent" if _SERVICES[name] == "agent" else root))
                elif service.venv is not None:
                    _gateway_process(home, service, cwd, executable, paths)
                else:
                    _require(cwd == service.directory)
            end = _identity(process)
        except (FileNotFoundError, ProcessLookupError):
            if _identity(process) is None:
                continue
            raise
        if end is not None:
            _require(start == end)
            own_process_seen |= pid == os.getpid()
            active.pop(pid, None)
    _require(own_process_seen and not active)


def collect_references(home: Path) -> set[Path]:
    """Protect restart targets and runtime references or decline the entire sweep."""
    try:
        _directory(home)
        refs = set()
        bundles = _configured(home, refs)
        services = _services(home, refs, bundles)
        _processes(home, refs, services)
        _require(services == _services(home, refs, bundles))
        for root in tuple(refs):
            if root.parent == home / "releases":
                refs.add(_release_venv(home, root))
        return refs
    except ReleaseBlocked:
        raise
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError, ImportError):
        raise ReleaseBlocked("release_references_unverified") from None


def require_unused_environment(home: Path, candidate: Path) -> None:
    """No missing history exceptions for writes. Include the management process itself."""
    control = home / ".boyi-deploy/v3"
    require_release_lock(control)
    _venv(home, candidate)
    refs = collect_references(home)
    if read_json(control / "handover.json")["phase"] not in {"complete", "aborted"}:
        raise ReleaseBlocked("handover_unfinished")
    for name in ("current", "previous"):
        for slot in identities(control, read_json(control / f"{name}.json")).values():
            directory = _directory(home / "releases" / slot.sha)
            refs.add(_release_venv(home, directory))
    require_release_lock(control)
    require_unmounted(candidate)
    if any(root == candidate or root.samefile(candidate) for root in refs if root.parent == candidate.parent):
        raise ReleaseBlocked("channel_environment_in_use")
