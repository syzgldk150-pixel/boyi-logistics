"""Prove that additive Agent and Console dependencies leave the independent receipt site intact."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile

from scripts.verify_locked_environment import read_lock
from shared.release_slot import ReleaseBlocked
from .gateway_bundle import HOME, LOCKS, _directory, _environment, _file, require_new_environment
from .release_references import require_unused_environment


def verify_isolation(stage: Path, candidate: Path, *, home: Path = HOME, new_identity: str = "") -> Path:
    """Called under the release lock after build_release_virtualenvs verified both candidate locks."""
    def digests(root):
        return {name: hashlib.sha256(_file(root / name, home=home)).hexdigest() for name in LOCKS}

    original, staged = digests(home), digests(stage)
    if staged == original:
        raise ValueError("no_dependency_change")
    for name in LOCKS:
        if original[name] == staged[name]:
            continue
        # Check each changed lock separately, including a joint slot upgrade.
        if not read_lock(home / name).items() < read_lock(stage / name).items():
            raise ValueError(f"{Path(name).parent.name}_dependencies_not_additive")

    # The slot launcher uses the candidate by absolute path. The independent
    # site and both original service links must retain the original runtime.
    previous = _environment(home, original)
    if candidate != _environment(home, staged, new_identity=new_identity) or candidate.samefile(previous):
        raise ValueError("candidate_environment_mismatch")
    for name in ("agent", "console"):
        link = home / name / ".venv"
        if not link.is_symlink() or link.resolve(strict=True) != previous:
            raise ValueError("original_environment_mismatch")

    verifier = stage / "agent/scripts/verify_locked_environment.py"
    for name in LOCKS:
        subprocess.run(
            [previous / "bin/python", "-I", "-B", verifier, home / name, "--python-version", "3.10"],
            check=True, timeout=60, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    return previous


# The deployed CPython build has this standard-library extension installed
# separately. Both known-good environments have this exact binary.
_SQLITE_SHA256 = "b12abb3f69d059aa544ecf6898d380c0f7b87b6c15e780fda574f5e57d99535d"
_SQLITE_PROBE = """import importlib.util, sys
if importlib.util.find_spec('_sqlite3') is None:
    sys.exit(42)
import sqlite3
with sqlite3.connect(':memory:') as db:
    assert db.execute('SELECT 1').fetchone() == (1,)
"""


def ensure_channel_sqlite(candidate: Path, original: Path, *, home: Path = HOME, new_identity: str = "") -> None:
    """Only supply a missing extension to an isolated, unused candidate under the release lock."""
    def probe():
        return subprocess.run(
            [candidate / "bin/python", "-I", "-B", "-c", _SQLITE_PROBE],
            timeout=15, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode

    site = Path("lib/python3.10/site-packages")
    extension = "_sqlite3" + sysconfig.get_config_var("EXT_SUFFIX")
    target = candidate / site / extension
    _directory(target.parent, home=home)
    existing = target.exists() or target.is_symlink()
    if existing:
        if hashlib.sha256(_file(target, home=home)).hexdigest() != _SQLITE_SHA256:
            raise ValueError("channel_sqlite_digest_mismatch")
    result = probe()
    if result == 0:
        return
    if not new_identity:
        raise ReleaseBlocked("isolated_rebuild_required")
    if (existing or result != 42 or sys.version_info[:2] != (3, 10)
            or not (candidate / "bin/python").samefile(original / "bin/python")):
        raise ValueError("channel_sqlite_unverified")
    parent = target.parent.stat()
    python = (original / "bin/python").stat()

    def check_write():
        require_new_environment(candidate, new_identity, home=home)
        require_unused_environment(home, candidate)
        # The census can take time. Recheck the actual paths after it, too.
        require_new_environment(candidate, new_identity, home=home)
        _directory(target.parent, home=home)
        if (not os.path.samestat(parent, target.parent.stat())
                or any(not os.path.samestat(python, (root / "bin/python").stat()) for root in (candidate, original))
                or any((home / name / ".venv").resolve(strict=True) != original for name in ("agent", "console"))):
            raise ReleaseBlocked("channel_environment_changed")

    check_write()
    source = original / site / extension
    source_info = source.lstat()
    data = _file(source, home=home)
    if hashlib.sha256(data).hexdigest() != _SQLITE_SHA256:
        raise ValueError("channel_sqlite_digest_mismatch")
    # Stage outside the candidate. The final census must see all open descriptors
    # and mappings, including our own, without needing PID exemptions.
    with tempfile.NamedTemporaryFile(dir=candidate.parent) as staged:
        staged.write(data)
        staged.flush()
        os.fsync(staged.fileno())
        staged_info = os.fstat(staged.fileno())
        check_write()
        directory = os.open(target.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if (not os.path.samestat(parent, os.fstat(directory))
                    or not os.path.samestat(source_info, source.lstat()) or _file(source, home=home) != data
                    or not os.path.samestat(staged_info, os.lstat(staged.name))
                    or _file(Path(staged.name), home=home) != data):
                raise ReleaseBlocked("channel_environment_changed")
            os.link(staged.name, target.name, dst_dir_fd=directory, follow_symlinks=False)
            os.fsync(directory)
        finally:
            os.close(directory)
    require_new_environment(candidate, new_identity, home=home)
    if not os.path.samestat(staged_info, target.lstat()) or _file(target, home=home) != data:
        raise ReleaseBlocked("channel_environment_changed")
    if probe() != 0:
        raise ValueError("channel_sqlite_probe_failed")
    print("slot_channel_sqlite=verified")


if __name__ == "__main__":
    reason = "ISOLATION_UNVERIFIED"
    try:
        candidate, new_identity = Path(sys.argv[1]), sys.argv[2]
        original = verify_isolation(Path(__file__).resolve().parents[3], candidate, new_identity=new_identity)
        if not Path(sys.prefix).samefile(original):
            raise ReleaseBlocked("invalid_management_environment")
        reason = "SQLITE_UNVERIFIED" if new_identity else "ISOLATED_REBUILD_REQUIRED"
        ensure_channel_sqlite(candidate, original, new_identity=new_identity)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, subprocess.SubprocessError):
        print(f"slot_receipt_runtime=blocked reason={reason}", file=sys.stderr)
        # A refusal must not expose package details, paths or subprocess output.
        raise SystemExit(1) from None
