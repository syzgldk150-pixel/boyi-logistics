"""Prove that additive Console dependencies leave the independent receipt site intact."""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys

from scripts.verify_locked_environment import read_lock
from .gateway_bundle import HOME, LOCKS, _environment, _file


def verify_isolation(stage: Path, candidate: Path, *, home: Path = HOME) -> None:
    """Called under the release lock after build_release_virtualenvs verified both candidate locks."""
    def digests(root):
        return {name: hashlib.sha256(_file(root / name, home=home)).hexdigest() for name in LOCKS}

    original, staged = digests(home), digests(stage)
    if original["agent/requirements.lock"] != staged["agent/requirements.lock"]:
        raise ValueError("agent_dependencies_changed")
    console = "console/requirements.lock"
    if not read_lock(home / console).items() < read_lock(stage / console).items():
        raise ValueError("console_dependencies_not_additive")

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


if __name__ == "__main__":
    try:
        verify_isolation(Path(__file__).resolve().parents[3], Path(sys.argv[1]))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        # A refusal must not expose package details, paths or subprocess output.
        raise SystemExit(1) from None
