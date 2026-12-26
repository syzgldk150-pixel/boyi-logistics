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
from .coordinator import identities, read_json
from .gateway_bundle import HOME, LOCKS, _directory, _environment, _file


def verify_isolation(stage: Path, candidate: Path, *, home: Path = HOME) -> Path:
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
    if candidate != _environment(home, staged) or candidate.samefile(previous):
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


def ensure_channel_sqlite(candidate: Path, original: Path, *, home: Path = HOME) -> None:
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
    if target.exists() or target.is_symlink():
        if hashlib.sha256(_file(target, home=home)).hexdigest() != _SQLITE_SHA256:
            raise ValueError("channel_sqlite_digest_mismatch")
    result = probe()
    if result == 0:
        return
    if (result != 42 or sys.version_info[:2] != (3, 10)
            or not (candidate / "bin/python").samefile(original / "bin/python")):
        raise ValueError("channel_sqlite_unverified")
    control = home / ".boyi-deploy/v3"
    if read_json(control / "handover.json")["phase"] not in {"complete", "aborted"}:
        raise ValueError("handover_unfinished")
    for name in ("current", "previous"):
        for slot in identities(control, read_json(control / f"{name}.json")).values():
            release = read_json(home / "releases" / slot.sha / "release.json")
            if Path(release["venv"]).samefile(candidate):
                raise ValueError("channel_environment_in_use")

    data = _file(original / site / extension, home=home)
    if hashlib.sha256(data).hexdigest() != _SQLITE_SHA256:
        raise ValueError("channel_sqlite_digest_mismatch")
    # An exclusive link publishes the complete file without replacing any path.
    with tempfile.NamedTemporaryFile(dir=target.parent) as staged:
        staged.write(data)
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, target)
    if probe() != 0:
        raise ValueError("channel_sqlite_probe_failed")
    print("slot_channel_sqlite=verified")


if __name__ == "__main__":
    try:
        candidate = Path(sys.argv[1])
        original = verify_isolation(Path(__file__).resolve().parents[3], candidate)
        ensure_channel_sqlite(candidate, original)
    except (OSError, ValueError, RuntimeError, KeyError, ReleaseBlocked, subprocess.SubprocessError):
        # A refusal must not expose package details, paths or subprocess output.
        raise SystemExit(1) from None
