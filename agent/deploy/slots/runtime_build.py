"""Prepare one slot runtime under the release flock. Never mutate a reusable environment."""
from __future__ import annotations

from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile

from scripts.verify_locked_environment import dependency_diff, read_lock
from shared.release_slot import ReleaseBlocked
from . import receipt_runtime, runtime_identity as runtime, sqlite_runtime
from .coordinator import identities, read_json, require_release_lock
from .host import Host, verify_packages


REFUSALS = frozenset({
    "missing_release_lock", "invalid_management_environment", "runtime_upgrade_required", "runtime_operation_invalid",
    "handover_unfinished", "registry_changed", "runtime_requires_shared", "runtime_manifest_invalid", "runtime_base_mismatch",
    "runtime_lock_conflict", "runtime_wheel_unpinned", "runtime_wheel_unverified", "runtime_install_failed",
    "runtime_changed", "release_tree_conflict", "runtime_cache_unsafe", "runtime_cache_ambiguous",
    "runtime_revision_invalid", "initial_lock_mismatch", "runtime_isolation_failed", "runtime_policy_invalid",
    "runtime_binding_invalid", "runtime_build_mismatch", "runtime_sqlite_mismatch", "invalid_gateway_environment",
})


def _require(ok, reason):
    if not ok:
        raise ReleaseBlocked(reason)


def verify_management(home, stage):
    original = runtime.management_environment(home, sys)
    verify_packages(original, stage / "agent/scripts/verify_locked_environment.py", [home / p for p in runtime.LOCKS])
    return original


def _lock_bytes(home, trees, expected):
    files = {path: runtime._file(trees[Path(path).parts[0]] / path, home=home) for path in runtime.LOCKS}
    _require({path: runtime._hash(data) for path, data in files.items()} == expected, "runtime_changed")
    return files


def verify_controllers(home, stage, operation, scope, requested, candidate_locks):
    control = home / ".boyi-deploy/v3"
    if operation == "prepare":
        _require(scope == "shared" and requested is None and not os.path.lexists(control), "runtime_upgrade_required")
        return
    _require(operation == "publish" and scope in ("shared", "agent", "console"), "runtime_operation_invalid")
    journal = control / "handover.json"
    record = read_json(journal) if os.path.lexists(journal) else None
    if record is not None:
        _require(record["phase"] in ("complete", "aborted"), "handover_unfinished")
    active = read_json(control / "current.json")
    current = identities(control, active)
    path = control / "previous.json"
    prior = read_json(path) if os.path.lexists(path) else None
    if record is None:
        _require(prior is None and all(target.epoch == 1 for target in current.values()), "registry_changed")
    elif record["phase"] == "complete":
        _require(prior is not None and record["new"] == active and record["old"] == prior, "registry_changed")
    else:
        _require(record["old"] == active, "registry_changed")
        _require(prior is not None or all(target.epoch == 1 for target in current.values()), "registry_changed")
    checker = Host(None, None, None)
    active_facts = checker.select_runtime(current)
    checker.verify_rollback_environment(current)
    incumbent = checker.python.parent.parent
    match = runtime.V2_NAME.fullmatch(incumbent.name)
    same = (match[1] if match else None) == requested
    _require(scope == "shared" or same, "runtime_requires_shared")
    trees = [stage, home / "releases" / current["agent"].sha]
    if prior is not None:
        previous = identities(control, prior)
        checker.select_runtime(previous)
        checker.verify_rollback_environment(previous)
        trees.append(home / "releases" / previous["agent"].sha)
    if requested or match:
        runtime.require_readers(home, trees)
    # Use the actual current pair, even after checking the previous controller.
    # stdout is reserved for the environment name consumed by publish.sh.
    live_trees = {name: home / "releases" / target.sha for name, target in current.items()}
    live = _lock_bytes(home, live_trees, dict(active_facts.locks))
    candidate = _lock_bytes(home, dict.fromkeys(current, stage), candidate_locks)
    for line in dependency_diff(live, candidate, preview=False):
        print(line, file=sys.stderr)
    if scope != "shared":
        return incumbent


def _approved_artifacts(home, stage, locks, digest):
    """The tracked policy, not a discovered cache entry, authorizes every byte used to rebuild."""
    parent = home / ".boyi-deploy/runtime-artifacts"
    folder = parent / digest
    try:
        for path in (parent, folder):
            runtime._directory(path, home=home, private=True)
        raw = runtime._file(folder / "manifest.json", home=home)
    except (OSError, ValueError):
        raise ReleaseBlocked("runtime_manifest_invalid") from None
    _require(runtime._hash(raw) == digest, "runtime_manifest_invalid")
    manifest = json.loads(raw)
    runtime.validate_manifest(manifest, locks, digest)
    base = Path(manifest["python"])
    _require(sqlite_runtime.trusted_base(base) == manifest["build"]["executable_sha256"], "runtime_base_mismatch")
    required = {}
    for path in runtime.LOCKS:
        for key, (_, version) in read_lock(stage / path).items():
            _require(required.setdefault(key, version) == version, "runtime_lock_conflict")
    pinned = []
    for filename, expected in manifest["wheels"].items():
        parts = filename.split("-")
        _require(len(parts) in (5, 6) and required.pop(re.sub(r"[-_.]+", "-", parts[0]).lower(), None) == parts[1],
                 "runtime_wheel_unpinned")
        wheel = folder / filename
        try:
            info = wheel.lstat()
        except OSError:
            raise ReleaseBlocked("runtime_wheel_unverified") from None
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and wheel.resolve(strict=True) == wheel
                 and runtime.owner_mode(info, home=home) and sqlite_runtime._digest(wheel) == expected,
                 "runtime_wheel_unverified")
        pinned.append(f"{wheel.as_uri()} --hash=sha256:{expected}\n")
    _require(not required, "runtime_wheel_unpinned")
    return manifest, "".join(pinned)


def install(venv, manifest, requirements):
    with tempfile.TemporaryDirectory(dir=venv.parent) as scratch:
        pins = Path(scratch) / "approved.txt"
        pins.write_text(requirements, encoding="utf-8")
        env = {"LANG": "C.UTF-8", "PATH": "/usr/bin:/bin", "HOME": scratch, "TMPDIR": scratch,
               "PIP_CONFIG_FILE": os.devnull, "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        for command in (
            [manifest["python"], "-I", "-B", "-m", "venv", venv],
            [venv / "bin/python", "-I", "-B", "-m", "pip", "install", "--disable-pip-version-check",
             "--no-input", "--no-index", "--no-deps", "--no-cache-dir", "--only-binary=:all:",
             "--no-compile", "--require-hashes", "--requirement", pins],
        ):
            try:
                subprocess.run(command, env=env, cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=300, check=True)
            except (OSError, subprocess.SubprocessError):
                raise ReleaseBlocked("runtime_install_failed") from None


def seal(home, venv, identity, manifest):
    """Commit with a single no-replace link. A partial directory is never a ready runtime."""
    runtime.require_new_environment(venv, identity, home=home)
    info = venv.stat()
    record = dict(protocol=2, name=venv.name, device=info.st_dev, inode=info.st_ino,
                  lock_digest=runtime.joint_digest(manifest["locks"]), manifest=manifest)
    data = runtime._encode(record) + b"\n"
    with tempfile.NamedTemporaryFile(dir=venv.parent) as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
        require_release_lock(home / ".boyi-deploy/v3")
        runtime.require_new_environment(venv, identity, home=home)
        directory = os.open(venv, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _require(os.path.samestat(info, os.fstat(directory))
                     and os.path.samestat(os.fstat(output.fileno()), os.lstat(output.name))
                     and runtime._file(Path(output.name), home=home, private=True) == data, "runtime_changed")
            os.link(output.name, runtime.READY, dst_dir_fd=directory, follow_symlinks=False)
            os.fsync(directory)
        finally:
            os.close(directory)
    runtime.ready_record(home, venv, manifest["locks"])


def _choose(home, stage, sha, locks, digest, incumbent):
    release = home / "releases" / sha
    if os.path.lexists(release):
        meta = read_json(release / "release.json")
        _require(isinstance(meta, dict) and isinstance(meta.get("runtime", {}), dict)
                 and meta.get("runtime", {}).get("manifest_sha256") == digest, "release_tree_conflict")
        exact = runtime.check_binding(home, stage, meta, locks)
        _require(incumbent is None or exact == incumbent, "release_tree_conflict")
        return exact
    if incumbent is not None:
        return incumbent
    if digest is None:
        return runtime.environment(home, locks)
    # All incomplete attempts stay quarantined by absence of the ready record.
    # Never pick whichever completed generation happens to sort first.
    base = home / ".boyi-venvs"
    runtime._directory(base, home=home)
    ready = []
    for root in base.glob(f"runtime-deps-v2-{digest}-*"):
        _require(runtime.V2_NAME.fullmatch(root.name) and root.resolve(strict=True) == root and root.is_dir(),
                 "runtime_cache_unsafe")
        if os.path.lexists(root / runtime.READY):
            runtime.ready_record(home, root, locks)
            ready.append(root)
    _require(len(ready) <= 1, "runtime_cache_ambiguous")
    return ready[0] if ready else None


def prepare_runtime(stage, *, sha, scope, operation, home=runtime.HOME, isolation=None):
    _require(isinstance(sha, str) and re.fullmatch("[0-9a-f]{40}", sha), "runtime_revision_invalid")
    control = home / ".boyi-deploy/v3"
    require_release_lock(control)
    locks = runtime.lock_digests(stage, stage, home=home)
    digest = runtime.policy(stage, home=home, legacy=False)
    original = verify_management(home, stage)
    incumbent = verify_controllers(home, stage, operation, scope, digest, locks)
    baseline = runtime.lock_digests(home, home, home=home)
    same_locks = locks == baseline
    _require(same_locks or operation == "publish", "initial_lock_mismatch")
    if not same_locks:
        receipt_runtime.require_additive(stage, home, baseline, locks)
    _require(isolation is None or isolation == ("read-only" if same_locks else "additive"), "runtime_changed")
    venv = _choose(home, stage, sha, locks, digest, incumbent)
    identity, manifest = "", None
    if venv is None:
        manifest, pins = _approved_artifacts(home, stage, locks, digest)
        require_release_lock(control)
        venv = home / ".boyi-venvs" / f"runtime-deps-v2-{digest}-{secrets.token_hex(16)}"
        venv.mkdir(mode=0o700)
        info = venv.stat()
        identity = f"{info.st_dev}:{info.st_ino}"
        runtime.require_new_environment(venv, identity, home=home)
        install(venv, manifest, pins)
    _require(same_locks or not venv.samefile(original), "invalid_management_environment")
    # No site-enabled verifier can run until the exact candidate's isolated
    # executable/ABI and SQLite origin have been authenticated.
    runtime.check_sqlite(venv, locks, home=home, new_identity=identity,
                         allow_missing=not same_locks, approved=manifest)
    verify_packages(venv, stage / "agent/scripts/verify_locked_environment.py", [stage / p for p in runtime.LOCKS])
    with redirect_stdout(sys.stderr):
        status = receipt_runtime.main(stage, venv, identity, read_only=same_locks, home=home, approved=manifest)
    _require(status == 0, "runtime_isolation_failed")
    require_release_lock(control)
    _require(runtime.policy(stage, home=home, legacy=False) == digest
             and runtime.lock_digests(stage, stage, home=home) == locks, "runtime_changed")
    if identity:
        runtime.check_sqlite(venv, locks, home=home, new_identity=identity, approved=manifest)
        seal(home, venv, identity, manifest)
    runtime.binding(home, venv, locks, digest)
    return venv


def main(argv):
    try:
        operation, sha, scope, isolation = argv
        selected = prepare_runtime(Path(__file__).resolve().parents[3], sha=sha, scope=scope, operation=operation,
                                   isolation=isolation)
        print(selected.name)
        return 0
    except Exception as exc:
        reason = "runtime_unverified"
        if str(exc) in REFUSALS:
            reason = str(exc)
        elif str(exc) in receipt_runtime._DETAILS:
            reason = receipt_runtime._DETAILS[str(exc)]
        elif isinstance(exc, (ReleaseBlocked, ValueError)):
            verified = runtime.sqlite_reason(ValueError(str(exc)))
            if verified != "sqlite_environment_unverified":
                reason = verified
        print(f"slot_runtime=blocked reason={reason}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
