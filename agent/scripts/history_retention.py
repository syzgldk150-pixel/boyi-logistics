"""Offline and daily retention for Direct execution details. Dry run unless --apply."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import sys
import time

HOME = Path("/home/boyce")
CALLS = "automation_plugin_invocations"
LEASES = "automation_project_generation_leases"
RECEIPTS = "automation_write_attempt_receipts"
EXPIRED = "执行详情已按保留期限清理，原请求不会重新执行"
RESULT = f"JSON_OBJECT('history_expired',TRUE,'message','{EXPIRED}')"
REFERENCE = "JSON_OBJECT('retained_from','generation.execution_metadata')"

# Invocation times are UTC; lease and receipt writers use the database clock.
# Provider calls can have a different generation from the parent invocation.
# Exclude the whole family if there is live work or arrival-publication evidence.
CLOSED = f"""
    i.finished_at IS NOT NULL AND i.finished_at <= @cut_utc
    AND BINARY i.status IN ('COMPLETED','FAILED','CANCELLED','WRITE_OUTCOME_UNKNOWN')
    AND i.plugin_id <> '' AND i.automation_id <> ''
    AND i.source IN ('scheduler','console','feishu','events','harness','webhook')
    AND i.plugin_id NOT REGEXP 'finance|settlement|reconcil|receipt_audit'
    AND NOT EXISTS (SELECT 1 FROM {LEASES} busy
        WHERE busy.invocation_id=i.invocation_id AND (busy.released_at IS NULL
        OR BINARY busy.outcome NOT IN ('SUCCEEDED','WRITE_VERIFIED','FAILED_BEFORE_WRITE','WRITE_OUTCOME_UNKNOWN')
        OR EXISTS (SELECT 1 FROM {RECEIPTS} linked WHERE linked.lease_id=busy.lease_id
           AND (NOT (linked.invocation_id <=> i.invocation_id)
             OR BINARY linked.automation_id <> BINARY busy.automation_id OR linked.generation <> busy.generation))))
    AND NOT EXISTS (SELECT 1 FROM {RECEIPTS} proof
        WHERE proof.invocation_id=i.invocation_id AND
        (BINARY proof.outcome NOT IN ('WRITE_VERIFIED','NOT_APPLIED','WRITE_OUTCOME_UNKNOWN')
         OR (proof.operation='network.request' AND proof.action='feishu.sheet.replace')))
"""
SETTLED = f"""
    {CLOSED} AND i.status <> 'WRITE_OUTCOME_UNKNOWN'
    AND BINARY l.outcome IN ('SUCCEEDED','WRITE_VERIFIED','FAILED_BEFORE_WRITE')
    AND l.released_at < @cut_local - INTERVAL 7 DAY
    AND NOT EXISTS (SELECT 1 FROM {RECEIPTS} pending
        WHERE pending.lease_id=l.lease_id AND (
          BINARY pending.outcome NOT IN ('WRITE_VERIFIED','NOT_APPLIED')
          OR NOT (pending.invocation_id <=> l.invocation_id)
          OR pending.scan_recovery_payload_json IS NOT NULL
          OR pending.legacy_scope_quarantined_at IS NOT NULL))
"""


@dataclass(frozen=True)
class Policy:
    table: str
    alias: str
    key: str
    joins: str
    eligible: str
    detail: str
    assignments: str

    @property
    def pk(self):
        return f"{self.alias}.{self.key}"


POLICIES = {
    "calls": Policy(
        CALLS, "i", "invocation_id", "",
        f"""{CLOSED}
        AND i.finished_at < @cut_utc - INTERVAL IF(i.status='COMPLETED',7,30) DAY
        AND (i.result_json IS NOT NULL OR i.error_summary IS NOT NULL)
        AND COALESCE(JSON_CONTAINS_PATH(i.result_json,'one','$.history_expired'),0)=0
        AND NOT EXISTS (SELECT 1 FROM agent_review_requests review
                        WHERE review.invocation_id=i.invocation_id)
        AND NOT EXISTS (SELECT 1 FROM automation_scan_snapshot_heads head
                        WHERE head.owner_invocation_id=i.invocation_id)
        """,
        "result_json",
        f"result_json={RESULT},error_summary=IF(error_summary IS NULL,NULL,'{EXPIRED}')",
    ),
    "leases": Policy(
        LEASES, "l", "lease_id",
        f"""JOIN {CALLS} i ON i.invocation_id=l.invocation_id
        JOIN automation_project_generations g ON g.automation_id=l.automation_id AND g.generation=l.generation""",
        f"""{SETTLED}
        AND JSON_CONTAINS_PATH(l.runtime_metadata_json,'one','$.retained_from')=0
        AND l.runtime_metadata_json=JSON_EXTRACT(g.snapshot_json,'$.execution_metadata')""",
        "runtime_metadata_json", f"runtime_metadata_json={REFERENCE}",
    ),
    "receipts": Policy(
        RECEIPTS, "r", "receipt_id",
        f"""JOIN {LEASES} l ON l.lease_id=r.lease_id AND l.invocation_id=r.invocation_id
             AND l.automation_id=r.automation_id AND l.generation=r.generation
        JOIN {CALLS} i ON i.invocation_id=r.invocation_id""",
        f"""{SETTLED} AND BINARY r.outcome IN ('WRITE_VERIFIED','NOT_APPLIED')
        AND r.updated_at < @cut_local - INTERVAL 30 DAY
        AND r.execution_resource_keys_json IS NOT NULL
        AND r.scan_recovery_payload_json IS NULL AND r.legacy_scope_quarantined_at IS NULL""",
        "execution_resource_keys_json", "execution_resource_keys_json=NULL",
    ),
}


def _session(db, *, readonly):
    if not db.get_autocommit():
        raise ValueError("dedicated autocommit connection required")
    with db.cursor() as cur:
        if readonly:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
        else:
            cur.execute("SET SESSION TRANSACTION READ WRITE")
        cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
        cur.execute("SET SESSION innodb_lock_wait_timeout=1, lock_wait_timeout=2")
        cur.execute("SET @cut_utc=UTC_TIMESTAMP(6), @cut_local=NOW(6)")


_PREVIEW = """,IF(i.preview_consumed_by IS NULL AND JSON_EXTRACT(i.arguments_json,'$.dry_run')=true
                AND i.status='COMPLETED',1,0) AS preview,
              IF(JSON_EXTRACT(i.arguments_json,'$.dry_run')=true,
                 JSON_UNQUOTE(JSON_EXTRACT(i.result_json,'$.meta.observed_at')),NULL) AS observed"""


def _extra(policy):
    if policy.table == LEASES:
        return (",SHA2(CAST(l.runtime_metadata_json AS CHAR CHARACTER SET utf8mb4),256) AS rendered,"
                "l.runtime_metadata_sha256 AS digest,l.updated_at AS modified")
    if policy.table == CALLS:
        return _PREVIEW + ",i.updated_at AS modified,i.finished_at AS finished,i.status AS state"
    return ",r.updated_at AS modified,r.outcome AS state"


def _batches(cur, policy):
    # Fixed PK ranges also bound scans on sparse days with few expired records.
    pk = policy.pk
    extra = _extra(policy)
    verified = set()
    last = ""
    while True:
        cur.execute(f"SELECT /*+ MAX_EXECUTION_TIME(4000) */ {policy.key} AS k FROM {policy.table} "
                    f"WHERE {policy.key}>%s ORDER BY {policy.key} LIMIT 256", (last,))
        keys = cur.fetchall()
        if not keys:
            return
        end = keys[-1]["k"]
        cur.execute(f"""SELECT /*+ MAX_EXECUTION_TIME(8000) */ {pk} AS k,
                   COALESCE(JSON_STORAGE_SIZE({policy.alias}.{policy.detail}),0) AS amount{extra}
                   FROM {policy.table} {policy.alias} FORCE INDEX (PRIMARY) {policy.joins}
                   WHERE {pk}>%s AND {pk}<=%s AND {policy.eligible} ORDER BY {pk}""", (last, end))
        page = cur.fetchall()
        if policy.table == LEASES:
            _verify_lease_copies(cur, page, verified)
        batch, size = {}, 0
        for row in page:
            if row.get("preview") and not _expired_preview(row["observed"]):
                continue
            amount = row.pop("amount")
            if batch and (size + amount > 8 * 1024**2 or len(batch) >= 128):
                yield batch, size
                batch, size = {}, 0
            batch[row["k"]] = row
            size += amount
        if batch:
            yield batch, size
        last = end


def _params(items):
    return ",".join(["%s"] * len(items))


def _expired_preview(observed):
    # The live preview TTL is fifteen minutes. Apply the longer retention
    # window to the observation too, and preserve ambiguous observations.
    from datetime import datetime, timedelta, timezone

    try:
        stamp = datetime.fromisoformat(observed.replace("Z", "+00:00"))
        return stamp.tzinfo is not None and stamp < datetime.now(timezone.utc) - timedelta(days=7)
    except (AttributeError, TypeError, ValueError):
        return False


def _verify_lease_copies(cur, page, verified):
    # Validate one original per distinct (JSON representation, canonical
    # digest). The join already checks the immutable generation copy. Do not
    # send thousands of identical documents over the remote database link.
    missing = {(row["rendered"], row["digest"]): row["k"] for row in page
               if (row["rendered"], row["digest"]) not in verified}
    if not missing:
        return
    ids = list(missing.values())
    cur.execute(f"""SELECT /*+ MAX_EXECUTION_TIME(5000) */ lease_id,
                    runtime_metadata_json AS meta FROM {LEASES}
                    WHERE lease_id IN ({_params(ids)})""", ids)
    found = {}
    for record in cur.fetchall():
        raw = record["meta"]
        canonical = json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False)
        found[(hashlib.sha256(raw.encode()).hexdigest(),
               hashlib.sha256(canonical.encode()).hexdigest())] = record["lease_id"]
    if missing != found:
        raise ValueError("invalid lease digest")
    verified.update(missing)


def _compact(db, cur, p, items):
    # A short transaction locks only this batch's exact target keys. Recheck
    # the full eligibility rule inside it, including any newly linked work.
    ids = list(items)
    db.begin()
    try:
        extra = _extra(p)
        cur.execute(f"""SELECT /*+ MAX_EXECUTION_TIME(8000) */ {p.pk} AS k{extra}
                    FROM {p.table} {p.alias} FORCE INDEX (PRIMARY) {p.joins}
                    WHERE {p.pk} IN ({_params(ids)}) AND {p.eligible}
                    ORDER BY {p.pk} FOR UPDATE OF {p.alias} NOWAIT""", ids)
        if {row["k"]: row for row in cur.fetchall()} != items:
            raise RuntimeError("candidate changed during retention")
        cur.execute(f"UPDATE {p.table} SET {p.assignments},updated_at=updated_at "
                    f"WHERE {p.key} IN ({_params(ids)})", ids)
        if cur.rowcount != len(ids):
            raise RuntimeError("incomplete retention batch")
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _emit(report):
    print(json.dumps(report, sort_keys=True), flush=True)


def run_retention(db, *, apply=False, limit=None, guard=nullcontext, progress=False):
    if type(apply) is not bool or (limit is not None and (type(limit) is not int or limit < 1)):
        raise ValueError("invalid retention options")
    _session(db, readonly=not apply)
    report = dict(mode="apply" if apply else "plan",
                  counts=dict.fromkeys(POLICIES, 0), batches=0, candidate_bytes=0)
    if progress:
        _emit(report)
    checkpoint = time.monotonic()
    with db.cursor() as cur:
        for name, policy in POLICIES.items():
            for items, size in _batches(cur, policy):
                if apply:
                    with guard():
                        _compact(db, cur, policy, items)
                    time.sleep(0.05)
                report["counts"][name] += len(items)
                report["batches"] += 1
                report["candidate_bytes"] += size
                if limit is not None and report["batches"] >= limit:
                    return report
                if progress and time.monotonic()-checkpoint >= 30:
                    _emit(report)
                    checkpoint = time.monotonic()
    return report


@contextmanager
def _deploy_guard():
    with (HOME / ".boyi-deploy/release.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        yield


def _connect():
    # Use the same pinned, deployment-managed bootstrap as the Agent. No
    # second credential file, system Python fallback or unrelated imports.
    root = HOME / "agent"
    if (pwd.getpwuid(os.geteuid()).pw_name != "boyce" or Path.cwd() != root.resolve()
            or Path(sys.prefix).resolve() != (root / ".venv").resolve()
            or "MIGRATION_ENV_FILE" in os.environ):
        raise RuntimeError("unexpected maintenance environment")
    spec = importlib.util.spec_from_file_location("_retention_db", root / "scripts/migration_connection.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.connect(root)


def _execute(args):
    # A distinct job mutex survives Python package upgrades. No history,
    # temporary dumps or lock files are written by this utility.
    job = os.open(HOME / ".boyi-maintenance/retention", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if args.apply:
            fcntl.flock(job, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with _deploy_guard():
            db = _connect()
        with closing(db):
            result = run_retention(db, apply=args.apply, limit=args.max_batches,
                                   guard=_deploy_guard, progress=True)
            _emit({**result, "finished": True})
    finally:
        os.close(job)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--max-batches", type=int)
    args = parser.parse_args(argv)
    if args.max_batches is not None and args.max_batches < 1:
        parser.error("invalid batch limit")
    for attempt in range(3):
        try:
            _execute(args)
            return 0
        except BlockingIOError:
            print("retention=busy", file=sys.stderr, flush=True)
            if not args.apply or attempt == 2:
                return 75
            time.sleep(300)
        except Exception as exc:
            # No SQL, paths, request identifiers, connection details or payloads.
            error = exc.args[0] if exc.args and type(exc.args[0]) is int else None
            _emit(dict(retention="failed", category=type(exc).__name__, errno=error))
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
