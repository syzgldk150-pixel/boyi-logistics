"""Read-only release history check. Report only counters, never invocation or job details."""
from __future__ import annotations

import argparse
import json
import sys

from agent.release_history import release_history
from agent.release_safety import read_only_session
from scripts.migration_connection import connect
from scripts.release_scope import SERVICE_V2_PLUGIN_IDS
from scripts.run_migrations import PROJECT_ROOT


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--breakdown", action="store_true", help="group blockers by plugin, generation and action set")
    args = parser.parse_args(argv)
    try:
        report = release_history(
            lambda: read_only_session(connect(PROJECT_ROOT)),
            breakdown_plugins=SERVICE_V2_PLUGIN_IDS if args.breakdown else None,
        )
    except Exception:
        print("release_history=unavailable", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["blockers"]))


if __name__ == "__main__":
    raise SystemExit(main())
