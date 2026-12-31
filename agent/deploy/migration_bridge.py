"""Offline review input for two specific additive migrations. No database or file writes."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess

from deploy.release_archive import git_hashes
from scripts.run_migrations import MIGRATION_NAME_RE, migration_catalog_digest, reviewed_successor


REPOSITORY = Path(__file__).resolve().parents[2]
# Only the migration catalogues in these immutable objects are evidence.
SOURCES = {
    148: "c86cd5dd906413867cfef4dfbad056577cb07abb",
    149: "8c7ffa07169c94f8f5751974b762781f0eea6f71",
    150: "0dde7bb171a511f5cdfb1c7fa9b5f23bc4f982ad",
}


def catalogue(repo: Path, version: int) -> dict[str, str]:
    commit = SOURCES[version]
    raw = subprocess.check_output(
        ["git", "--no-replace-objects", "ls-tree", "-rz", "--name-only", commit, "--", "agent/migrations"],
        cwd=repo, stderr=subprocess.DEVNULL, timeout=30,
    )
    paths = []
    for path in raw.decode("utf-8").split("\0"):
        if path.count("/") == 2 and path.endswith(".sql"):
            if not MIGRATION_NAME_RE.fullmatch(Path(path).name):
                raise ValueError("Invalid migration name in source commit")
            paths.append(path)
    if len(paths) != version:
        raise ValueError("Unexpected migration count in source commit")
    return {Path(k).name: v for k, v in git_hashes(repo, commit, paths).items()}


def proposal(successor: int, *, repo: Path = REPOSITORY) -> tuple[str, str, str]:
    """Require an unmodified prefix and one exact successor. Never authorize a live tree."""
    if successor not in (149, 150):
        raise ValueError("Unsupported migration bridge")
    required = catalogue(repo, successor - 1)
    expanded = catalogue(repo, successor)
    added = expanded.keys() - required.keys()
    if len(added) != 1 or not required.items() <= expanded.items():
        raise ValueError("Migration history changed between source commits")
    name, = added
    approval = (migration_catalog_digest(required), name, expanded[name])
    reviewed_successor(required, approval)
    return approval


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("successor", type=int, choices=(149, 150))
    args = parser.parse_args()
    print(f"APPROVED_NEXT_MIGRATION = {proposal(args.successor)!r}")


if __name__ == "__main__":
    main()
