"""Prove that additive Agent and Console dependencies leave the independent receipt site intact."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile

from scripts.verify_locked_environment import read_lock
from shared.release_slot import ReleaseBlocked
from .runtime_identity import (
    HOME, LOCKS, _directory, _file, check_sqlite, environment, lock_digests, original_environment, require_new_environment,
)
from .sqlite_runtime import Facts, verified_artifact
from .release_references import require_unused_environment


def require_additive(stage, home, original, staged):
    """Check before installing any wheels and again at the isolation boundary."""
    if staged == original:
        raise ValueError("no_dependency_change")
    for name in LOCKS:
        if original[name] == staged[name]:
            continue
        # Check each changed lock separately, including a joint slot upgrade.
        if not read_lock(home / name).items() < read_lock(stage / name).items():
            raise ValueError(f"{Path(name).parent.name}_dependencies_not_additive")


def verify_isolation(stage: Path, candidate: Path, *, home: Path = HOME, new_identity: str = "") -> Path:
    """Called under the release lock after verifying both candidate locks."""
    original = lock_digests(home, home, home=home)
    staged = lock_digests(stage, stage, home=home)
    require_additive(stage, home, original, staged)
    # The slot launcher uses the candidate by absolute path. The independent
    # site and both original service links must retain the original runtime.
    previous = original_environment(home, original)
    if candidate != environment(home, staged, candidate=candidate, new_identity=new_identity) or candidate.samefile(previous):
        raise ValueError("candidate_environment_mismatch")

    verifier = stage / "agent/scripts/verify_locked_environment.py"
    for name in LOCKS:
        subprocess.run(
            [previous / "bin/python", "-I", "-B", verifier, home / name, "--python-version", "3.10"],
            check=True, timeout=60, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PIP_CONFIG_FILE": os.devnull,
                 "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"},
        )

    return previous


def ensure_channel_sqlite(candidate: Path, original: Path, *, locks, home: Path = HOME,
                          new_identity: str = "", approved=None) -> Facts:
    """Provision only a proven missing extension in a newly owned additive slot."""
    pending = check_sqlite(candidate, locks, home=home, new_identity=new_identity, allow_missing=True, approved=approved)
    if pending.source != "missing":
        return pending
    if not new_identity:
        raise ReleaseBlocked("sqlite_missing")
    if sys.version_info[:2] != (3, 10) or not (candidate / "bin/python").samefile(original / "bin/python"):
        raise ValueError("sqlite_abi_mismatch")
    target = pending.target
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
    reference = check_sqlite(original, lock_digests(home, home, home=home), home=home)
    if reference.build != pending.build:
        raise ValueError("sqlite_abi_mismatch")
    if reference.source != "external" or reference.origin != reference.target:
        raise ValueError("sqlite_untrusted_origin")
    source = reference.target
    source_info = source.lstat()
    data = verified_artifact(_file(source, home=home))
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
    try:
        verified = check_sqlite(candidate, locks, home=home, new_identity=new_identity, approved=approved)
        if (verified.build != pending.build or verified.source != "external" or verified.origin != target
                or verified.sqlite_version != reference.sqlite_version):
            raise ValueError("sqlite_wrong_loaded_copy")
    except (ValueError, OSError):
        raise ValueError("sqlite_reprobe_failed") from None
    print("slot_channel_sqlite=verified")
    return verified


# Do not return arbitrary validation text, paths or subprocess output to the publisher.
_DETAILS = {
    "original_environment_mismatch": "ORIGINAL_LINK_INVALID",
    "sqlite_original_link_invalid": "ORIGINAL_LINK_INVALID",
    "agent_dependencies_not_additive": "LOCK_NOT_ADDITIVE",
    "console_dependencies_not_additive": "LOCK_NOT_ADDITIVE",
    "sqlite_abi_mismatch": "SQLITE_ABI_MISMATCH",
    "sqlite_digest_mismatch": "SQLITE_DIGEST_MISMATCH",
    "sqlite_untrusted_origin": "SQLITE_ORIGIN_UNVERIFIED",
    "sqlite_untrusted_interpreter": "SQLITE_INTERPRETER_UNVERIFIED",
    "sqlite_environment_changed": "SQLITE_ENVIRONMENT_CHANGED",
    "sqlite_invalid_evidence": "SQLITE_INVALID_EVIDENCE",
    "sqlite_untrusted_site": "SQLITE_SITE_UNVERIFIED",
    "sqlite_existing_target": "SQLITE_EXISTING_TARGET",
    "sqlite_missing": "SQLITE_MISSING",
    "sqlite_probe_failed": "SQLITE_PROBE_FAILED",
    "sqlite_reprobe_failed": "SQLITE_REPROBE_FAILED",
    "channel_environment_in_use": "SQLITE_CANDIDATE_IN_USE",
    "handover_unfinished": "HANDOVER_UNFINISHED",
    "missing_release_lock": "RELEASE_LOCK_UNVERIFIED",
    "release_references_unverified": "SQLITE_REFERENCES_UNVERIFIED",
    "channel_environment_changed": "SQLITE_ENVIRONMENT_CHANGED",
}


def main(stage: Path, candidate: Path, new_identity: str, *, read_only: bool, home: Path = HOME, approved=None) -> int:
    reason = "ISOLATION_UNVERIFIED"
    try:
        locks = lock_digests(stage, stage, home=home)
        if read_only:
            if locks != lock_digests(home, home, home=home):
                raise ValueError("unexpected_dependency_change")
            reason = "SQLITE_UNVERIFIED" if new_identity else "ISOLATED_REBUILD_REQUIRED"
            facts = check_sqlite(candidate, locks, home=home, new_identity=new_identity, approved=approved)
        else:
            original = verify_isolation(stage, candidate, home=home, new_identity=new_identity)
            if not Path(sys.prefix).samefile(original):
                raise ReleaseBlocked("invalid_management_environment")
            reason = "SQLITE_UNVERIFIED" if new_identity else "ISOLATED_REBUILD_REQUIRED"
            facts = ensure_channel_sqlite(candidate, original, locks=locks, home=home, new_identity=new_identity,
                                          approved=approved)
        print(f"slot_sqlite=verified role=candidate source={facts.source}")
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, subprocess.SubprocessError) as exc:
        detail = _DETAILS.get(str(exc), "EVIDENCE_UNVERIFIED")
        print(f"slot_receipt_runtime=blocked reason={reason} detail={detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4) or sys.argv[3:] not in ([], ["--read-only"]):
        raise SystemExit(2)
    raise SystemExit(main(Path(__file__).resolve().parents[3], Path(sys.argv[1]), sys.argv[2],
                          read_only=bool(sys.argv[3:])))
