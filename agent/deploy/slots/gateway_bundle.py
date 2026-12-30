"""Build a standalone receiver from a pinned release. Never install or start a unit."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


if __package__:
    from . import runtime_identity as runtime
else:
    import runpy
    from types import SimpleNamespace

    helper = Path(__file__).resolve(strict=True).with_name("runtime_identity.py")
    if helper.is_symlink() or not helper.is_file():
        raise SystemExit("gateway_blocked=runtime_tool_unavailable")
    runtime = SimpleNamespace(**runpy.run_path(str(helper)))

HOME = runtime.HOME
_file, _directory = runtime._file, runtime._directory
check_sqlite, owner_mode = runtime.check_sqlite, runtime.owner_mode
TEMPLATES = Path(__file__).resolve().parents[1]
VERIFIER = TEMPLATES.parent / "scripts/verify_locked_environment.py"
STATE = {"feishu": "agent/feishu/state", "wechat": "agent/agent/state/wechat_bot"}
ENTRY = {"feishu": "feishu.gateway", "wechat": "agent.wechat_bot.gateway"}
LOCKS = runtime.LOCKS
COMMON = (
    "agent/agent/__init__.py", "agent/agent/channel_inbox.py", "agent/agent/runtime_config.py",
    "shared/__init__.py", "shared/mysql_connection.py",
)
MEMBERS = {
    "feishu": tuple("agent/feishu/" + f + ".py" for f in ("__init__", "bot", "gateway", "gateway_inbox")),
    "wechat": (
        "agent/agent/channel_reader.py", "agent/agent/release_activity.py",
        *("agent/agent/wechat_bot/" + f + ".py" for f in (
            "__init__", "channel", "gateway", "ilink", "receipts", "tokens")),
        *("shared/" + f + ".py" for f in (
            "async_work", "identity_permissions", "identity_repository", "logistics_tables",
            "plugin_management", "runtime_repositories", "wechat_bot", "wechat_bot_repository")),
    ),
}


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _identity(kind, sha):
    _require(kind in STATE and re.fullmatch("[a-f0-9]{40}", sha), "invalid_gateway_identity")


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def _members(kind, read):
    data = {path: read(path) for path in (*COMMON, *MEMBERS[kind])}
    # Pinned releases before order cards have no decoder. Keep their whitelist and digest intact.
    if (b"order_events" in data.get("agent/feishu/gateway.py", b"")
            or b"from feishu.order_events import" in data.get("agent/feishu/bot.py", b"")):
        path = "agent/feishu/order_events.py"
        data[path] = read(path)
    # Older readers predate FailureTracker. Never add code from a different revision.
    if b"from agent.channel_history import" in data.get("agent/agent/channel_reader.py", b""):
        for path in ("agent/agent/channel_history.py", "agent/migrations/sqlite/001_channel_history.sql"):
            data[path] = read(path)
    return data


def _source(kind, sha, data, locks):
    result = dict(protocol=1, kind=kind, sha=sha, locks=locks,
                  files={name: _hash(content) for name, content in data.items()})
    result["source_digest"] = _hash(_encode(result))
    return result


def source_digest(kind, sha):
    """Hash committed blobs only. Run in the reviewed Git repository, never on ECS."""
    _identity(kind, sha)

    def git(*args):
        return subprocess.run(["git", "--no-replace-objects", *args], check=True, timeout=15,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout

    _require(git("cat-file", "-t", sha) == b"commit\n", "invalid_gateway_commit")

    def blob(name):
        return git("cat-file", "blob", f"{sha}:{name}")

    return _source(kind, sha, _members(kind, blob), {p: _hash(blob(p)) for p in LOCKS})["source_digest"]


def _unit_lines(home, kind, root, venv):
    """Both historical layouts use the same reviewed service directives."""
    description = {"feishu": "Feishu event receiver", "wechat": "WeChat poller"}[kind]
    return (
        "[Unit]", f"Description=Boyi standalone {description}",
        "After=network-online.target", "Wants=network-online.target", "",
        "[Service]", "Type=simple", "User=boyce", "Group=boyce", "UMask=0077",
        f"WorkingDirectory={root}/agent",
        f"Environment=PYTHONPATH={root}:{root}/agent",
        "Environment=PYTHONNOUSERSITE=1",
        f"Environment=BOYI_{kind.upper()}_GATEWAY=1",
        f"Environment=BOYI_GATEWAY_SERVICE={kind}",
        f"ExecStart={venv}/bin/python -B -m {ENTRY[kind]}",
        "NoNewPrivileges=true", "PrivateTmp=true", "ProtectSystem=strict",
        f"ReadWritePaths={home / STATE[kind]}",
        "Restart=on-failure", "RestartSec=5", "",
        "[Install]", "WantedBy=multi-user.target", "",
    )


def legacy_unit_sha256(home, kind, sha, venv):
    """Exact pre-8599979b main unit, independent of installed or release templates."""
    _identity(kind, sha)
    header = "# Offline template only. Replace both reviewed placeholders before installation."
    lines = _unit_lines(home, kind, home / "releases" / sha, venv)
    return _hash("\n".join((header, *lines)).encode())


def _validate_unit_v1(text, home, kind, sha, venv):
    """Freeze the v1 directives independently of future installation templates."""
    directives = tuple(filter(None, _unit_lines(home, kind, home / "gateways" / kind / sha, venv)))
    # No extra sections, continuations, environment overrides or additional paths.
    lines = tuple(line for line in text.split("\n") if line and not line.startswith("#"))
    _require(lines == directives and "/releases/" not in text
             and not any(c in text for c in ("\x00", "\r", "\\")), "invalid_gateway_template")


def render_unit(kind, sha, venv, *, home=HOME, templates=None):
    _identity(kind, sha)
    _require(venv.parent == home / ".boyi-venvs" and runtime.managed_name(venv.name),
             "invalid_gateway_venv")
    template = (TEMPLATES if templates is None else templates) / f"{kind}-gateway.service.example"
    _require(not template.is_symlink(), "invalid_gateway_template")
    text = template.read_text(encoding="utf-8").replace(str(HOME), str(home))
    text = text.replace("@SHA@", sha).replace("@VENV@", venv.name)
    _validate_unit_v1(text, home, kind, sha, venv)
    return text


def _verify(directory, home, kind, sha, expected):
    _directory(directory, private=True)
    meta = json.loads(_file(directory / "gateway.json", private=True))
    _require(isinstance(meta, dict), "invalid_gateway_metadata")
    data = _members(kind, lambda name: _file(directory / name, private=True))
    unit_name = f"boyi-{kind}-gateway.service"
    unit = _file(directory / unit_name, private=True)
    unit_digest = _hash(unit)
    _require(unit_digest == meta.get("unit_sha256"), "gateway_unit_mismatch")
    _require(isinstance(meta.get("venv"), str), "invalid_gateway_metadata")
    venv = runtime.environment(home, meta.get("locks"), candidate=Path(meta["venv"]))
    _validate_unit_v1(unit.decode("utf-8"), home, kind, sha, venv)
    generated = _source(kind, sha, data, meta["locks"])
    generated.update(venv=str(venv), unit_sha256=unit_digest)
    if runtime.V2_NAME.fullmatch(venv.name):
        generated["runtime"] = runtime.ready_record(home, venv, meta["locks"])[1]
    _require(_encode(meta) == _encode(generated) and (expected is None or expected == meta["source_digest"]),
             "gateway_digest_mismatch")
    state = home / STATE[kind]
    _directory(state, private=True)
    link = directory / STATE[kind]
    _require(link.is_symlink() and link.readlink() == state, "gateway_state_mismatch")
    # Check the exact tree without listing or following the shared state directory.
    allowed = {directory / name for name in (*data, "gateway.json", unit_name, STATE[kind])}
    parents = {p for f in allowed for p in f.parents if p.is_relative_to(directory)}
    for parent in parents:
        _directory(parent, private=True)
        _require(set(parent.iterdir()) <= (allowed | parents), "unexpected_gateway_member")
    return meta


def verify_bundle(directory: Path, *, home=HOME, expected=None):
    """Read-only verification used under the caller's release lock. Does not execute code."""
    kind, sha = directory.parent.name, directory.name
    _identity(kind, sha)
    _require(directory == home / "gateways" / kind / sha, "invalid_gateway_path")
    _directory(directory.parent.parent, private=True)
    _directory(directory.parent, private=True)
    return _verify(directory, home, kind, sha, expected)


# A short-lived isolated interpreter imports the reviewed modules only. No runtime
# config, database, SDK connection, receiver main(), or real delivery is invoked.
_PROBE = r"""
import importlib.util
from importlib.metadata import version
import os
from pathlib import Path
import sys

def guard(event, args):
    if event in {"socket.connect", "socket.bind", "socket.getaddrinfo", "subprocess.Popen", "sqlite3.connect",
                 "os.exec", "os.system", "os.rename", "os.remove", "os.mkdir"}:
        raise PermissionError("gateway_probe_side_effect")
    if event == "open":
        name, _, flags = args
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
            raise PermissionError("gateway_probe_write")
        if not isinstance(name, int):
            path = Path(os.fsdecode(name))
            if ("state" in path.parts or path.name.startswith((".env", "credentials.", "secrets."))
                    and path.name != "secrets.py" and "__pycache__" not in path.parts):
                raise RuntimeError("gateway_probe_configuration")
sys.addaudithook(guard)
root = Path.cwd().parent
sys.path[:0] = [str(root / "agent"), str(root)]
if sys.version_info[:2] != (3, 10):
    raise RuntimeError("unexpected_interpreter")
# Normal SDK imports run with site enabled. Reject a different resolution
# before import and check what the receiver actually loaded afterwards.
if (importlib.util.find_spec("_sqlite3").origin != sys.argv[2] or
        importlib.util.find_spec("sqlite3").origin != sys.argv[3]):
    raise RuntimeError("unexpected_sqlite_origin")
import agent.runtime_config
import dotenv
import pymysql
entry = importlib.import_module(sys.argv[1])
if not callable(entry.main if sys.argv[1] == "feishu.gateway" else entry.serve):
    raise RuntimeError("missing_gateway_main")
if sys.argv[1] == "feishu.gateway":
    if version("lark-oapi") != "1.5.3":
        raise RuntimeError("unverified_feishu_sdk")
else:
    from Crypto.Cipher import AES
    from Crypto.Util import Padding
    if "agent.channel_history" in sys.modules:
        sys.modules["agent.channel_history"].history_schema()
import _sqlite3
import sqlite3
if (_sqlite3.__spec__.origin != sys.argv[2] or getattr(_sqlite3, "__file__", "built-in") != sys.argv[2]
        or sqlite3.__file__ != sys.argv[3] or sqlite3.sqlite_version != sys.argv[4]):
    raise RuntimeError("unexpected_sqlite_runtime")
for name, module in tuple(sys.modules.items()):
    if name.partition(".")[0] in {"agent", "feishu", "shared"}:
        if not Path(module.__file__).resolve(strict=True).is_relative_to(root):
            raise RuntimeError("external_gateway_module")
"""


def _probe(directory, meta, facts):
    child = subprocess.run(
        [str(Path(meta["venv"]) / "bin/python"), "-I", "-B", "-c", _PROBE, ENTRY[meta["kind"]],
         str(facts.origin) if facts.origin else "built-in", str(facts.wrapper), facts.sqlite_version],
        cwd=directory / "agent", env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(directory)},
        timeout=25, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    _require(child.returncode == 0, "gateway_import_failed")


def _lock_archive(home, locks):
    # Outside both immutable trees so old readers still see exactly the v1 members.
    return home / ".boyi-deploy/gateway-locks" / runtime.joint_digest(locks)


def _archive_names(archive):
    return {path: archive / (Path(path).parent.name + ".lock") for path in LOCKS}


def _checked_files(files, locks):
    _require({p: _hash(data) for p, data in files.items()} == locks, "gateway_locks_unverified")
    return files


def archived_locks(home, locks):
    """Return the original bytes, or None only for a missing historical archive."""
    archive = _lock_archive(home, locks)
    try:
        _directory(archive.parent, home=home, private=True)
        _directory(archive, home=home, private=True)
    except FileNotFoundError:
        return None
    names = _archive_names(archive)
    _require(set(archive.iterdir()) == set(names.values()), "gateway_locks_unverified")
    files = {path: _file(target, home=home, private=True) for path, target in names.items()}
    return _checked_files(files, locks)


def _lock_files(home, meta, lock_root):
    locks = meta["locks"]
    saved = archived_locks(home, locks)
    if saved is not None:
        _require(lock_root is None, "gateway_locks_already_archived")
        return saved
    release = home / "releases" / meta["sha"]
    if lock_root is not None:
        # Explicit recovery of an old bundle after retirement. Never execute a tool from this input.
        _require(not os.path.lexists(release) and lock_root.is_absolute(), "invalid_gateway_lock_source")
    root = release if lock_root is None else lock_root
    try:
        _directory(root, home=home, private=True)
        files = {p: _file(root / p, home=home) for p in LOCKS}
    except FileNotFoundError:
        raise ValueError("gateway_locks_unavailable") from None
    return _checked_files(files, locks)


def _offline_probe(directory, meta, *, home, lock_root=None):
    files = _lock_files(home, meta, lock_root)
    facts = check_sqlite(Path(meta["venv"]), meta["locks"], home=home)
    python = Path(meta["venv"]) / "bin/python"
    # Only the reviewed management kit supplies executable code. Pass the exact
    # bytes we hashed, never a filename the selected interpreter would reopen.
    try:
        _file(VERIFIER, home=home)
    except (ValueError, OSError):
        raise ValueError("gateway_verifier_unavailable") from None
    env = {"LANG": "C.UTF-8", "PATH": "/usr/bin:/bin", "PIP_CONFIG_FILE": os.devnull}
    child = subprocess.run([python, "-IB", VERIFIER, "--check-pins-stdin"], cwd="/", env=env, timeout=60,
                           input=_encode({p: data.decode("utf-8") for p, data in files.items()}),
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    _require(child.returncode == 0 and child.stdout == b"locked_pins=ok\n", "gateway_packages_unverified")
    child = subprocess.run([python, "-IB", "-m", "pip", "check"], cwd="/", env=env,
                           timeout=60, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _require(child.returncode == 0, "gateway_packages_unverified")
    _probe(directory, meta, facts)
    return files


def _write(path, data):
    with path.open("xb") as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def _sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _archive_locks(home, locks, files):
    """Publish both files together under the caller's exclusive release lock."""
    if archived_locks(home, locks) is not None:
        return
    archive = _lock_archive(home, locks)
    archive.parent.mkdir(mode=0o700, exist_ok=True)
    _directory(archive.parent, home=home, private=True)
    with tempfile.TemporaryDirectory(dir=archive.parent, prefix=".prepare-") as temp:
        for path, target in _archive_names(Path(temp)).items():
            _write(target, files[path])
        _sync_directory(temp)
        _require(not os.path.lexists(archive), "gateway_lock_target_exists")
        Path(temp).rename(archive)
    _sync_directory(archive.parent)
    _sync_directory(archive.parent.parent)
    _require(archived_locks(home, locks) == files, "gateway_locks_unverified")


def prepare_bundle(kind, sha, expected, *, home=HOME, lock_root=None):
    """Publish the candidate directory only after a pinned, offline import succeeds."""
    _identity(kind, sha)
    _require(re.fullmatch("[0-9a-f]{64}", expected), "invalid_gateway_source_digest")
    lock = home / ".boyi-deploy/release.lock"
    _directory(lock.parent, home=home)
    _file(lock, home=home)
    with lock.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        destination = home / "gateways" / kind / sha
        if destination.exists() or destination.is_symlink():
            meta = verify_bundle(destination, home=home, expected=expected)
            files = _offline_probe(destination, meta, home=home, lock_root=lock_root)
            _archive_locks(home, meta["locks"], files)
            return meta

        _require(lock_root is None, "invalid_gateway_lock_source")
        release = home / "releases" / sha
        _directory(release, private=True)
        source = json.loads(_file(release / "release.json", private=True))
        data = _members(kind, lambda name: _file(release / name, home=home))
        locks = {p: _hash(_file(release / p, home=home)) for p in LOCKS}
        meta = _source(kind, sha, data, locks)
        _require(meta["source_digest"] == expected, "gateway_digest_mismatch")
        _require(isinstance(source, dict) and isinstance(source.get("venv"), str), "gateway_source_metadata_mismatch")
        venv = runtime.check_binding(home, release, source, locks)
        runtime.environment(home, locks, candidate=venv)
        if "runtime" in source:
            meta["runtime"] = source["runtime"]
        unit = render_unit(kind, sha, venv, home=home).encode()
        meta.update(venv=str(venv), unit_sha256=_hash(unit))
        _require(isinstance(source, dict) and source.get("venv") == meta["venv"]
                 and all(isinstance(source.get(k), str) and re.fullmatch("[a-f0-9]{64}", source[k])
                         for k in ("agent", "console", "shared")), "gateway_source_metadata_mismatch")
        state = home / STATE[kind]
        _directory(state, private=True)
        for parent in (destination.parent.parent, destination.parent):
            parent.mkdir(mode=0o700, exist_ok=True)
            _directory(parent, private=True)
        candidate = Path(tempfile.mkdtemp(dir=destination.parent, prefix=".prepare-"))
        try:
            for name in (*data, STATE[kind]):
                parent = candidate
                for part in Path(name).parts[:-1]:
                    parent /= part
                    parent.mkdir(mode=0o700, exist_ok=True)
            for name, content in data.items():
                _write(candidate / name, content)
            link = candidate / STATE[kind]
            link.symlink_to(state, target_is_directory=True)
            _write(candidate / f"boyi-{kind}-gateway.service", unit)
            _write(candidate / "gateway.json", _encode(meta) + b"\n")
            _verify(candidate, home, kind, sha, expected)
            files = _offline_probe(candidate, meta, home=home)
            _archive_locks(home, locks, files)
            _require(not destination.exists() and not destination.is_symlink(), "gateway_target_exists")
            candidate.rename(destination)
        except BaseException:
            shutil.rmtree(candidate)
            raise
        return meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    for action in ("source-digest", "prepare", "verify"):
        cmd = commands.add_parser(action)
        cmd.add_argument("--kind", required=True, choices=tuple(STATE))
        cmd.add_argument("--sha", required=True)
        if action == "prepare":
            cmd.add_argument("--lock-root", type=Path, help="Recover missing locks for an already retired source")
        if action != "source-digest":
            cmd.add_argument("--source-digest", required=action == "prepare")
    args = parser.parse_args()
    try:
        _identity(args.kind, args.sha)
        if args.operation == "source-digest":
            print(source_digest(args.kind, args.sha))
            return
        if args.operation == "prepare":
            meta = prepare_bundle(args.kind, args.sha, args.source_digest, home=HOME, lock_root=args.lock_root)
        else:
            directory = HOME / "gateways" / args.kind / args.sha
            meta = verify_bundle(directory, home=HOME, expected=args.source_digest)
            if args.source_digest:
                _offline_probe(directory, meta, home=HOME)
        print(json.dumps({k: meta[k] for k in ("kind", "sha", "source_digest", "unit_sha256")}
                         | dict(venv=Path(meta["venv"]).name, operation=args.operation,
                                locks_checked=bool(args.source_digest),
                                locks_archived=archived_locks(HOME, meta["locks"]) is not None,
                                import_checked=bool(args.source_digest), sqlite_checked=bool(args.source_digest),
                                services_changed=0), sort_keys=True))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        parser.exit(1, f"gateway_blocked={reason}\n")


if __name__ == "__main__":
    main()
