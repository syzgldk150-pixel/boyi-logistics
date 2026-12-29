"""Build a standalone receiver from a pinned release. Never install or start a unit."""
from __future__ import annotations

import argparse
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import tempfile


HOME = Path("/home/boyce")
TEMPLATES = Path(__file__).resolve().parents[1]
STATE = {"feishu": "agent/feishu/state", "wechat": "agent/agent/state/wechat_bot"}
ENTRY = {"feishu": "feishu.gateway", "wechat": "agent.wechat_bot.gateway"}
LOCKS = ("agent/requirements.lock", "console/requirements.lock")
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


def _validate_unit_v1(text, home, kind, sha, venv):
    """Freeze the v1 directives independently of future installation templates."""
    root = home / "gateways" / kind / sha
    description = {"feishu": "Feishu event receiver", "wechat": "WeChat poller"}[kind]
    directives = (
        "[Unit]", f"Description=Boyi standalone {description}",
        "After=network-online.target", "Wants=network-online.target",
        "[Service]", "Type=simple", "User=boyce", "Group=boyce", "UMask=0077",
        f"WorkingDirectory={root}/agent",
        f"Environment=PYTHONPATH={root}:{root}/agent",
        "Environment=PYTHONNOUSERSITE=1",
        f"Environment=BOYI_{kind.upper()}_GATEWAY=1",
        f"Environment=BOYI_GATEWAY_SERVICE={kind}",
        f"ExecStart={venv}/bin/python -B -m {ENTRY[kind]}",
        "NoNewPrivileges=true", "PrivateTmp=true", "ProtectSystem=strict",
        f"ReadWritePaths={home / STATE[kind]}",
        "Restart=on-failure", "RestartSec=5",
        "[Install]", "WantedBy=multi-user.target",
    )
    # No extra sections, continuations, environment overrides or additional paths.
    lines = tuple(line for line in text.split("\n") if line and not line.startswith("#"))
    _require(lines == directives and "/releases/" not in text
             and not any(c in text for c in ("\x00", "\r", "\\")), "invalid_gateway_template")


def render_unit(kind, sha, venv, *, home=HOME, templates=None):
    _identity(kind, sha)
    _require(venv.parent == home / ".boyi-venvs" and re.fullmatch("runtime-deps-[a-f0-9]{64}", venv.name),
             "invalid_gateway_venv")
    template = (TEMPLATES if templates is None else templates) / f"{kind}-gateway.service.example"
    _require(not template.is_symlink(), "invalid_gateway_template")
    text = template.read_text(encoding="utf-8").replace(str(HOME), str(home))
    text = text.replace("@SHA@", sha).replace("@VENV@", venv.name)
    _validate_unit_v1(text, home, kind, sha, venv)
    return text


def owner_mode(info: os.stat_result, *, home=HOME, private=False) -> bool:
    """Allow historical 0664/0775 only in an owner-only home with a private primary group.

    Callers also check containment, file type, links and mount boundaries.
    """
    uid, gid = os.geteuid(), os.getegid()
    if info.st_uid != uid or info.st_mode & (0o077 if private else 0o002):
        return False
    if not info.st_mode & 0o020:
        return True
    try:
        base = home.lstat()
        if (not stat.S_ISDIR(base.st_mode) or home.resolve(strict=True) != home
                or base.st_mode & 0o077 or base.st_uid != uid or base.st_gid != gid or info.st_gid != gid):
            return False
        user, group = pwd.getpwuid(uid), grp.getgrgid(gid)
        return (user.pw_gid == gid and group.gr_name == user.pw_name
                and set(group.gr_mem) <= {user.pw_name}
                and [u.pw_uid for u in pwd.getpwall() if u.pw_gid == gid] == [uid]
                and [g.gr_name for g in grp.getgrall() if g.gr_gid == gid] == [user.pw_name])
    except (OSError, KeyError):
        return False


def _directory(path, *, home=HOME, private=False):
    info = path.lstat()
    _require(stat.S_ISDIR(info.st_mode) and path.resolve(strict=True) == path
             and owner_mode(info, home=home, private=private),
             "unsafe_gateway_directory")


def _file(path, *, home=HOME, private=False):
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and path.resolve(strict=True) == path
             and owner_mode(info, home=home, private=private)
             and info.st_size <= 8 * 1024 * 1024, "unsafe_gateway_file")
    return path.read_bytes()


def require_new_environment(venv, identity, *, home=HOME):
    """An unmarked directory is usable only by the invocation that created it."""
    _directory(venv, home=home, private=True)
    info = venv.stat()
    _require(venv.parent == home / ".boyi-venvs" and identity == f"{info.st_dev}:{info.st_ino}"
             and not os.path.lexists(venv / ".boyi-requirements.sha256"), "invalid_new_environment")


def _environment(home, locks, *, new_identity=""):
    _require(isinstance(locks, dict) and set(locks) == set(LOCKS)
             and all(isinstance(x, str) and re.fullmatch("[a-f0-9]{64}", x) for x in locks.values()),
             "invalid_gateway_locks")
    key = _hash("".join(f"{p.split('/')[0]}={locks[p]}\n" for p in LOCKS).encode())
    venv = home / ".boyi-venvs" / ("runtime-deps-" + key)
    _directory(venv, home=home)
    _directory(venv / "bin", home=home)
    python = venv / "bin/python"
    if new_identity:
        require_new_environment(venv, new_identity, home=home)
    else:
        _require(_file(venv / ".boyi-requirements.sha256", home=home).strip() == key.encode(),
                 "invalid_gateway_environment")
    _require(python.is_file() and os.access(python, os.X_OK)
             and not python.resolve(strict=True).is_relative_to(home / "releases"),
             "invalid_gateway_environment")
    return venv


def lock_digests(agent_tree, console_tree, *, home=HOME):
    """The two services can legitimately come from different release SHAs."""
    return {path: _hash(_file(tree / path, home=home))
            for path, tree in zip(LOCKS, (agent_tree, console_tree), strict=True)}


def original_environment(home, locks):
    original = _environment(home, locks)
    for name in ("agent", "console"):
        link = home / name / ".venv"
        try:
            valid = link.is_symlink() and link.resolve(strict=True) == original
        except (OSError, RuntimeError):
            valid = False
        _require(valid, "original_environment_mismatch")
    return original


def sqlite_reason(exc):
    # Do not pass arbitrary exception messages, paths or probe output to operator logs.
    if type(exc) is ValueError and str(exc) in {
        "sqlite_environment_mismatch", "sqlite_tool_unavailable", "sqlite_missing", "sqlite_untrusted_origin",
        "sqlite_untrusted_site", "sqlite_untrusted_interpreter", "sqlite_existing_target", "sqlite_invalid_evidence",
        "sqlite_probe_failed", "sqlite_abi_mismatch", "sqlite_digest_mismatch", "sqlite_environment_changed",
        "sqlite_original_link_invalid",
    }:
        return str(exc)
    if str(exc) == "original_environment_mismatch":
        return "sqlite_original_link_invalid"
    return "sqlite_environment_unverified"


def check_sqlite(venv, locks, *, home=HOME, new_identity="", allow_missing=False):
    """Only the new additive slot path can request a *report* of a missing extension."""
    try:
        _require(_environment(home, locks, new_identity=new_identity) == venv, "sqlite_environment_mismatch")
        if __package__:
            from .sqlite_runtime import inspect_environment
        else:
            # The standalone -I entry point has no package search path. Load
            # only its reviewed sibling, never a module from the receiver.
            import runpy
            tool = Path(__file__).resolve(strict=True).with_name("sqlite_runtime.py")
            _require(not tool.is_symlink() and tool.is_file(), "sqlite_tool_unavailable")
            inspect_environment = runpy.run_path(str(tool))["inspect_environment"]
        return inspect_environment(
            venv, locks, read_file=lambda path: _file(path, home=home),
            check_directory=lambda path: _directory(path, home=home),
            original=lambda: original_environment(home, lock_digests(home, home, home=home)),
            allow_missing=bool(new_identity and allow_missing),
        )
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ImportError) as exc:
        raise ValueError(sqlite_reason(exc)) from None


def _verify(directory, home, kind, sha, expected):
    _directory(directory, private=True)
    meta = json.loads(_file(directory / "gateway.json", private=True))
    _require(isinstance(meta, dict), "invalid_gateway_metadata")
    data = _members(kind, lambda name: _file(directory / name, private=True))
    unit_name = f"boyi-{kind}-gateway.service"
    unit = _file(directory / unit_name, private=True)
    unit_digest = _hash(unit)
    _require(unit_digest == meta.get("unit_sha256"), "gateway_unit_mismatch")
    venv = _environment(home, meta.get("locks"))
    _validate_unit_v1(unit.decode("utf-8"), home, kind, sha, venv)
    generated = _source(kind, sha, data, meta["locks"])
    generated.update(venv=str(venv), unit_sha256=unit_digest)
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


def _offline_probe(directory, meta, *, home):
    facts = check_sqlite(Path(meta["venv"]), meta["locks"], home=home)
    _probe(directory, meta, facts)


def _write(path, data):
    with path.open("xb") as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def prepare_bundle(kind, sha, expected, *, home=HOME):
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
            _offline_probe(destination, meta, home=home)
            return meta

        release = home / "releases" / sha
        _directory(release, private=True)
        source = json.loads(_file(release / "release.json", private=True))
        data = _members(kind, lambda name: _file(release / name, home=home))
        locks = {p: _hash(_file(release / p, home=home)) for p in LOCKS}
        meta = _source(kind, sha, data, locks)
        _require(meta["source_digest"] == expected, "gateway_digest_mismatch")
        venv = _environment(home, locks)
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
            _offline_probe(candidate, meta, home=home)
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
        if action != "source-digest":
            cmd.add_argument("--source-digest", required=action == "prepare")
    args = parser.parse_args()
    try:
        _identity(args.kind, args.sha)
        if args.operation == "source-digest":
            print(source_digest(args.kind, args.sha))
            return
        if args.operation == "prepare":
            meta = prepare_bundle(args.kind, args.sha, args.source_digest)
        else:
            directory = HOME / "gateways" / args.kind / args.sha
            meta = verify_bundle(directory, expected=args.source_digest)
            if args.source_digest:
                _offline_probe(directory, meta, home=HOME)
        print(json.dumps({k: meta[k] for k in ("kind", "sha", "source_digest", "unit_sha256")}
                         | dict(venv=Path(meta["venv"]).name, operation=args.operation,
                                import_checked=bool(args.source_digest), sqlite_checked=bool(args.source_digest),
                                services_changed=0), sort_keys=True))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        parser.exit(1, f"gateway_blocked={reason}\n")


if __name__ == "__main__":
    main()
