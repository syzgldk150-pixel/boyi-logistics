"""Read-only release activity check. Report only counters, never invocation or job details."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from agent.release_history import release_history
from agent.release_safety import read_only_session
from scripts.migration_connection import connect
from scripts.run_migrations import PROJECT_ROOT


def _prepared_root(sha: str) -> Path:
    """Use only the requested immutable revision and its original locked interpreter."""
    from deploy.slots.host import HOME, RELEASES, ROOT, verify_tree
    from shared.release_slot import SlotIdentity

    identity = SlotIdentity("agent", "A", sha, "candidate", ROOT, 1)
    directory = RELEASES / sha
    if (ROOT.exists() or ROOT.is_symlink() or directory != directory.resolve()
            or PROJECT_ROOT != directory / "agent" or Path.cwd() != directory):
        raise RuntimeError("invalid offline release")
    environment = Path(verify_tree(identity)["venv"])
    if (environment.parent != HOME / ".boyi-venvs" or environment.resolve() != environment
            or Path(sys.prefix).resolve() != environment):
        raise RuntimeError("offline environment mismatch")
    if os.environ.get("MIGRATION_ENV_FILE") != str(HOME / "agent" / ".env"):
        raise RuntimeError("offline configuration mismatch")
    return PROJECT_ROOT


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--breakdown", action="store_true", help="group current work by lifecycle state")
    parser.add_argument("--prepared-sha", help="verify the offline Agent tree before first installation")
    args = parser.parse_args(argv)
    try:
        root = _prepared_root(args.prepared_sha) if args.prepared_sha is not None else PROJECT_ROOT
        report = release_history(
            lambda: read_only_session(connect(root)),
            breakdown=args.breakdown,
        )
    except Exception:
        print("release_history=unavailable", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["blockers"]))


if __name__ == "__main__":
    raise SystemExit(main())
