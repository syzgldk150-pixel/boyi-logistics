"""Shared read-only runtime verification for slot management, the installed launcher and receivers.

This module is also installed beside launch.py. Only use the standard library and
the exact reviewed sqlite_runtime.py sibling, never import a release during validation.
"""
from __future__ import annotations

import ast
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat


HOME = Path("/home/boyce")
LOCKS = ("agent/requirements.lock", "console/requirements.lock")
POLICY = Path("agent/deploy/slots/runtime_policy.json")
READY = ".boyi-runtime.json"
LEGACY_MARKER = ".boyi-requirements.sha256"
V2_NAME = re.compile(r"runtime-deps-v2-([0-9a-f]{64})-[0-9a-f]{32}")
BOOT_FILES = ("launch.py", "runtime_identity.py", "sqlite_runtime.py")


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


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
             and not any(os.path.lexists(venv / name) for name in (LEGACY_MARKER, READY)), "invalid_new_environment")


def joint_digest(locks):
    _require(isinstance(locks, dict) and set(locks) == set(LOCKS)
             and all(isinstance(x, str) and re.fullmatch("[a-f0-9]{64}", x) for x in locks.values()),
             "invalid_gateway_locks")
    return _hash("".join(f"{p.split('/')[0]}={locks[p]}\n" for p in LOCKS).encode())


def managed_name(name):
    return bool(re.fullmatch(r"runtime-deps-[0-9a-f]{64}", name) or V2_NAME.fullmatch(name))


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def require_readers(home, trees):
    """The v1 bridge must be deployed before a v2 write or cross-generation rollback.

    Compare immutable, reviewed helpers. Do not test support by executing an
    arbitrary controller, parsing version substrings or modifying the live kit.
    """
    try:
        control = home / ".boyi-deploy/v3"
        _directory(control, home=home, private=True)
        reference = Path(__file__).resolve(strict=True).parent
        for name in BOOT_FILES:
            expected = _file(reference / name, home=home)
            _require(_file(control / name, home=home) == expected, "runtime_upgrade_required")
            for tree in trees:
                _require(_file(tree / POLICY.parent / name, home=home) == expected, "runtime_upgrade_required")
        for tree in trees:
            source = _file(tree / POLICY.parent / "host.py", home=home)
            declarations = [node.value for node in ast.parse(source).body
                            if isinstance(node, ast.Assign) and len(node.targets) == 1
                            and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "RUNTIME_PROTOCOL"]
            _require(len(declarations) == 1 and isinstance(declarations[0], ast.Constant)
                     and type(declarations[0].value) is int and declarations[0].value == 2, "runtime_upgrade_required")
    except (OSError, ValueError, RuntimeError, SyntaxError):
        raise ValueError("runtime_upgrade_required") from None


def policy(tree, *, home=HOME, legacy=True):
    path = tree / POLICY
    if not os.path.lexists(path):
        _require(legacy, "runtime_policy_invalid")
        return None  # Immutable releases predating the reader.
    raw = _file(path, home=home)
    obj = json.loads(raw)
    _require(raw == _encode(obj) + b"\n", "runtime_policy_invalid")
    if raw == b'{"protocol":1}\n':
        return None
    _require(isinstance(obj, dict) and set(obj) == {"protocol", "manifest_sha256"}
             and type(obj["protocol"]) is int and obj["protocol"] == 2
             and _digest(obj["manifest_sha256"]), "runtime_policy_invalid")
    return obj["manifest_sha256"]


def _sqlite_tools():
    if __package__:
        from . import sqlite_runtime
        return sqlite_runtime
    # The installed launcher and the offline receiver run with -I. Load only
    # the owner-controlled sibling, never a module selected by the receiver.
    import runpy
    from types import SimpleNamespace

    tool = Path(__file__).resolve(strict=True).with_name("sqlite_runtime.py")
    info = tool.lstat()
    _require(tool.resolve(strict=True) == tool and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and info.st_uid == os.geteuid() and not info.st_mode & 0o022, "sqlite_tool_unavailable")
    return SimpleNamespace(**runpy.run_path(str(tool)))


def validate_manifest(manifest, locks, digest):
    """The reviewed canonical manifest pins the executable, ABI, SQLite and wheel bytes."""
    _require(isinstance(manifest, dict)
             and set(manifest) == {"protocol", "generation", "locks", "python", "build", "sqlite", "wheels"}
             and type(manifest["protocol"]) is int and manifest["protocol"] == 2
             and type(manifest["generation"]) is int and manifest["generation"] > 0
             and manifest["locks"] == locks and _hash(_encode(manifest) + b"\n") == digest,
             "runtime_manifest_invalid")
    build, sql, wheels = (manifest[k] for k in ("build", "sqlite", "wheels"))
    _require(isinstance(build, dict) and set(build) == {
        "implementation", "version", "executable_sha256", "platform", "machine", "soabi", "suffix"}
        and all(isinstance(v, str) and v for v in build.values()) and _digest(build["executable_sha256"])
        and isinstance(manifest["python"], str) and Path(manifest["python"]).is_absolute()
        and isinstance(sql, dict) and set(sql) == {"source", "version", "rule", "module_sha256"}
        and sql["source"] in ("builtin", "base", "external")
        and isinstance(sql["version"], str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", sql["version"])
        and (sql["module_sha256"] is None if sql["source"] == "builtin" else _digest(sql["module_sha256"]))
        and isinstance(wheels, dict) and wheels and all(
            re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._+!-]*\.whl", name) and _digest(value)
            for name, value in wheels.items()), "runtime_manifest_invalid")
    tools = _sqlite_tools()
    tools.require_supported_build(tools.Build(**build))
    if sql["source"] == "external":
        _require((sql["rule"], sql["module_sha256"]) == (tools.LEGACY.rule_id, tools.LEGACY.sha256),
                 "runtime_manifest_invalid")
    else:
        _require(sql["rule"] is None, "runtime_manifest_invalid")


def ready_record(home, venv, locks):
    name = V2_NAME.fullmatch(venv.name)
    _require(name and venv.parent == home / ".boyi-venvs" and not os.path.lexists(venv / LEGACY_MARKER),
             "runtime_binding_invalid")
    _directory(venv, home=home, private=True)
    info = venv.stat()
    raw = _file(venv / READY, home=home, private=True)
    record = json.loads(raw)
    _require(isinstance(record, dict) and raw == _encode(dict(
        protocol=2, name=venv.name, device=info.st_dev, inode=info.st_ino,
        lock_digest=joint_digest(locks), manifest=record.get("manifest"))) + b"\n", "runtime_binding_invalid")
    validate_manifest(record["manifest"], locks, name[1])
    return record["manifest"], dict(protocol=2, manifest_sha256=name[1], ready_sha256=_hash(raw))


def binding(home, venv, locks, digest):
    """Never resolve a release by searching the cache or interpreting a missing v2 marker as v1."""
    if digest is None:
        _require(venv == home / ".boyi-venvs" / ("runtime-deps-" + joint_digest(locks)), "sqlite_environment_mismatch")
        return {}
    _, value = ready_record(home, venv, locks)
    _require(value["manifest_sha256"] == digest, "runtime_binding_invalid")
    return {"runtime": value}


def check_binding(home, tree, meta, locks):
    venv = Path(meta["venv"])
    expected = binding(home, venv, locks, policy(tree, home=home))
    _require(_encode(expected) == _encode({k: meta[k] for k in ("runtime",) if k in meta}),
             "runtime_binding_invalid")
    return venv


def environment(home, locks, *, candidate=None, new_identity=""):
    key = joint_digest(locks)
    legacy = home / ".boyi-venvs" / ("runtime-deps-" + key)
    venv = legacy if candidate is None else candidate
    _require(venv == legacy or (venv.parent == legacy.parent and V2_NAME.fullmatch(venv.name)),
             "sqlite_environment_mismatch")
    _directory(venv, home=home)
    _directory(venv / "bin", home=home)
    python = venv / "bin/python"
    if new_identity:
        require_new_environment(venv, new_identity, home=home)
    elif venv != legacy:
        ready_record(home, venv, locks)
    else:
        _require(not os.path.lexists(venv / READY)
                 and _file(venv / LEGACY_MARKER, home=home) == (key + "\n").encode(),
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
    original = environment(home, locks)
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
        "sqlite_original_link_invalid", "runtime_build_mismatch", "runtime_sqlite_mismatch",
        "runtime_manifest_invalid", "runtime_binding_invalid", "runtime_policy_invalid", "incompatible_shared_runtime",
    }:
        return str(exc)
    if str(exc) == "original_environment_mismatch":
        return "sqlite_original_link_invalid"
    return "sqlite_environment_unverified"


def check_sqlite(venv, locks, *, home=HOME, new_identity="", allow_missing=False, approved=None):
    """Only the new additive slot path can request a *report* of a missing extension."""
    try:
        environment(home, locks, candidate=venv, new_identity=new_identity)
        if not new_identity and V2_NAME.fullmatch(venv.name):
            approved, _ = ready_record(home, venv, locks)
        return _sqlite_tools().inspect_environment(
            venv, locks, read_file=lambda path: _file(path, home=home),
            check_directory=lambda path: _directory(path, home=home),
            original=lambda: original_environment(home, lock_digests(home, home, home=home)),
            allow_missing=bool(new_identity and allow_missing),
            approved=approved,
        )
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ImportError) as exc:
        raise ValueError(sqlite_reason(exc)) from None


def management_environment(home, interpreter):
    """Authenticate the original, independently installed bootstrap before selecting a slot."""
    locks = lock_digests(home, home, home=home)
    original = original_environment(home, locks)
    _require(interpreter.version_info[:2] == (3, 10) and Path(interpreter.prefix).samefile(original)
             and Path(interpreter.executable).samefile(original / "bin/python"), "invalid_management_environment")
    check_sqlite(original, locks, home=home)
    return original


def pair_binding(home, trees, data):
    """The installed launcher and controllers must agree on the exact service pair."""
    _require(set(trees) == set(data) == {"agent", "console"}, "incompatible_shared_runtime")
    a, c = data["agent"], data["console"]
    _require(a["shared"] == c["shared"] and a["venv"] == c["venv"], "incompatible_shared_runtime")
    if "fingerprints" in a or "fingerprints" in c:
        shared = a["fingerprints"]["shared"]
        _require(_digest(shared) and shared == c["fingerprints"]["shared"], "incompatible_shared_runtime")
    locks = lock_digests(trees["agent"], trees["console"], home=home)
    for name, tree in trees.items():
        check_binding(home, tree, data[name], locks)
    return Path(a["venv"]), locks


def check_release(home, trees, data, *, bootstrap=None):
    """Check immutable release data even when invoked by the standalone -I launcher."""
    original = management_environment(home, bootstrap) if bootstrap is not None else None
    venv, locks = pair_binding(home, trees, data)
    if venv != original:
        check_sqlite(venv, locks, home=home)
    return venv
