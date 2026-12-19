"""Entrypoint for staged release and installed, read-only status/controlled recovery."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys

from shared.release_slot import ReleaseBlocked, slot_request
from .coordinator import Coordinator, identities, manifest, read_json
from .host import DEFAULT_START_MIB, HOME, ROOT, START_MIB_BY_SCOPE, Host, memory_mib, verify_tree
from .provision import prepare


def check(manager, scope):
    required = START_MIB_BY_SCOPE.get(scope, DEFAULT_START_MIB)
    print(f"slot_infrastructure=installed available_mib={memory_mib()} scope={scope} required_mib={required}")
    if manager.journal.exists():
        print("handover_phase=" + read_json(manager.journal)["phase"])
    slots = manager.current()
    for name, target in slots.items():
        status = slot_request(target)
        print(json.dumps(dict(service=name, slot=target.slot, sha=target.sha, state=status["state"],
                              waiting=status["waiting"], blockers=status["blockers"],
                              owns_lock=status["evidence"].get("owns_lock")), sort_keys=True))
    manager.check(scope)
    manager.platform.verify_live(slots)
    for target in slots.values():
        verify_tree(target)
    agent = slots["agent"]
    manager.platform.code = HOME / "releases" / agent.sha
    manager.platform.python = Path(verify_tree(agent)["venv"]) / "bin/python"
    if manager.platform._migration("--check") != "migration_check=ok pending=0":
        raise ReleaseBlocked("migration_requires_maintenance")
    manager.platform.preflight(scope)
    print("slot_check=ok")


def versions(manager):
    if manager.journal.exists() and read_json(manager.journal)["phase"] not in ("complete", "aborted"):
        raise ReleaseBlocked("handover_needs_verification")
    slots = manager.current()
    hashes = {name: verify_tree(target)["fingerprints"] for name, target in slots.items()}
    if hashes["agent"]["shared"] != hashes["console"]["shared"]:
        raise ReleaseBlocked("scope_incompatible")
    data = manager.registry.read_bytes()
    if json.loads(data) != manifest(slots):
        raise ReleaseBlocked("registry_changed")
    print(hashlib.sha256(data).hexdigest(), hashes["agent"]["agent"],
          hashes["console"]["console"], hashes["agent"]["shared"])


def _cleanup(manager):
    # Never convert a completed activation into a retry or a rollback.
    try:
        from .retirement import retire
        counts = retire(manager)
        print("slot_cleanup=complete " + " ".join(f"{k}={n}" for k, n in counts.items()))
    except Exception:
        print("slot_cleanup=deferred reason=retirement_unverified")


def report_failure(manager):
    failure = getattr(manager, "failure", None)
    if failure:
        counts = ",".join(f"{key}:{n}" for key, n in sorted(failure["counts"].items())) or "unknown"
        print("slot_failure service={service} action={action} reason={reason}".format(**failure)
              + f" counts={counts}", flush=True)


def execute(args, manager):
    recovered = False
    if args.operation == "versions":
        return versions(manager)
    if args.operation in ("publish", "check", "rollback"):
        manager.platform.check_infrastructure()
    if args.operation == "check":
        return check(manager, args.scope)
    if args.operation == "prepare":
        return prepare(manager.platform)
    if args.operation == "resolve":
        result = manager.resolve()
    else:
        rollback = args.operation == "rollback"
        if rollback:
            previous = identities(ROOT, read_json(manager.previous))
            active = manager.current()
            changed = [key for key in previous if previous[key] != active[key]]
            if not changed:
                raise ReleaseBlocked("nothing_to_rollback")
            args.scope = changed[0] if len(changed) == 1 else "shared"
        try:
            with manager.platform.watch_memory():
                try:
                    result = manager.run(args.sha, args.scope, rollback=rollback)
                except Exception:
                    # Only a verified *already active* owner may finish a lost ACK.
                    # A failed or interrupted transfer remains fenced for inspection.
                    if (not getattr(manager, "record", None)
                            or manager.record["phase"] not in ("activating", "routing", "committed")):
                        raise
                    recovered = True
                    result = manager.resolve()
                    if result["phase"] != "complete":
                        raise ReleaseBlocked("activation_declined_incumbent_restored")
        finally:
            report_failure(manager)
            if manager.platform.minimum_mib is not None:
                print(f"slot_minimum_mib={manager.platform.minimum_mib}")
            for key, value in manager.platform.memory_stats.items():
                print(f"slot_memory {key}={value}")
            for phase, elapsed in manager.timings.items():
                print(f"release_timing phase={phase} elapsed_ms={elapsed}")
        # Post-activation memory pressure cannot justify duplicating work.
        # Preserve the confirmed registry and distinguish the failed budget.
        if result["phase"] == "complete" and manager.platform.low_memory.is_set():
            print("slot_memory_acceptance=failed")
    if result.get("scope") in ("agent", "console", "shared"):
        print("slot_scope=" + result["scope"])
    if args.operation != "resolve" and "handover_ms" in result:
        print(f"release_timing phase=handover elapsed_ms={result['handover_ms']}")
    print("slot_transaction=" + result["phase"])
    print("slot_registry=" + hashlib.sha256(manager.registry.read_bytes()).hexdigest(), flush=True)
    if (args.operation == "publish" and result["phase"] == "complete"
            and not recovered and not manager.platform.low_memory.is_set()):
        _cleanup(manager)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("check", "publish", "prepare", "rollback", "resolve", "versions"))
    parser.add_argument("--stage", type=Path)
    parser.add_argument("--sha")
    parser.add_argument("--venv", type=Path)
    parser.add_argument("--scope", choices=("agent", "console", "shared"), default="shared")
    parser.add_argument("--emergency", choices=("0", "1"), default="0")
    args = parser.parse_args()
    if HOME != Path.home() or os.geteuid() == 0:
        raise ReleaseBlocked("unexpected_account")
    if args.operation in ("publish", "prepare"):
        if (not args.stage or args.stage.parent != ROOT.parent or args.stage.resolve() != args.stage
                or args.stage != Path.cwd() or not args.sha or not args.venv):
            raise ReleaseBlocked("invalid_stage")
    elif args.stage or args.venv or args.sha:
        raise ReleaseBlocked("unexpected_stage")
    host = Host(args.stage, args.sha, args.venv, args.emergency == "1")
    manager = Coordinator(ROOT, host)
    if args.operation in ("check", "versions"):
        return execute(args, manager)
    # publish.sh's fd 9 already owns the same release flock. Re-locking the
    # inherited open description is safe and detects direct, unlocked launches.
    if args.stage:
        if not os.environ.get("BOYI_SCOPE_FINGERPRINTS"):
            raise ReleaseBlocked("missing_scope_fingerprints")
        if not os.path.samefile("/proc/self/fd/9", ROOT.parent / "release.lock"):
            raise ReleaseBlocked("missing_release_lock")
        fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return execute(args, manager)
    with (ROOT.parent / "release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return execute(args, manager)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ReleaseBlocked) else "operation_failed"
        print(f"slot_release=blocked reason={reason}", file=sys.stderr)
        sys.exit(1)
