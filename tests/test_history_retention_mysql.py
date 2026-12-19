"""Retention on a fresh, migrated loopback database. No production configuration or rows."""
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
import uuid

import pymysql
import pytest

from agent.automation_plugins.broker import _extract_write_target_ref
from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.orchestration.models import OrchestrationError
from scripts.history_retention import run_retention
from shared.automation_project_authorization import canonical_sha256
from shared.plugin_invocation_repository import PluginInvocationRepository
from shared.plugin_json import plugin_json, plugin_json_digest
from tests.mysql_isolated_fixtures import IsolatedProjectDatabase
from tests.mysql_migrated_database import database  # noqa: F401


pytestmark = pytest.mark.skipif(
    tuple(os.getenv(k) for k in ("RUN_MYSQL_INTEGRATION", "V3_ISOLATED_MYSQL", "AGENT_DB_HOST", "AGENT_DB_PORT"))
    != ("1", "1", "127.0.0.1", "33330"), reason="dedicated loopback MySQL 8 required",
)
WEEK, MONTH = 7 * 24, 30 * 24
UNKNOWN = "WRITE_OUTCOME_UNKNOWN"
DETAIL = "synthetic-only-description"
METADATA = {"schema": 1, "synthetic": "test-runtime" * 128}
TABLES = {
    "calls": ("automation_plugin_invocations", "invocation_id"),
    "leases": ("automation_project_generation_leases", "lease_id"),
    "receipts": ("automation_write_attempt_receipts", "receipt_id"),
}


@pytest.fixture(scope="module")
def project(database):
    assert (database.host, database.port) == ("127.0.0.1", 33330)
    assert database.database == "test_migrated_" + uuid.UUID(database.database.removeprefix("test_migrated_")).hex
    app = IsolatedProjectDatabase(database)
    snapshot = {"execution_metadata": METADATA}
    with database._connection(autocommit=True) as db, db.cursor() as cur:
        cur.execute("""UPDATE automation_project_generations SET snapshot_json=%s,snapshot_sha256=%s
                       WHERE automation_id=%s AND generation=1""",
                    (plugin_json(snapshot), plugin_json_digest(snapshot), app.project_id))
        assert cur.rowcount == 1
    return app


@pytest.fixture
def history(project):
    with project.helper._connection(autocommit=True) as db, db.cursor() as cur:
        cur.execute("SELECT DATABASE() AS db, @@port AS port, @@bind_address AS addr")
        assert cur.fetchone() == {"db": project.helper.database, "port": 33330, "addr": "127.0.0.1"}
        cur.execute("SET SESSION time_zone='+08:00'")
        rows = History(db, cur, project)
        try:
            yield rows
        finally:
            db.rollback()
            cur.execute("SET SESSION TRANSACTION READ WRITE")
            # Each test owns exactly these synthetic IDs inside this module's UUID database.
            for kind, (table, key) in reversed(TABLES.items()):
                if rows.ids[kind]:
                    cur.executemany(f"DELETE FROM {table} WHERE {key}=%s", [(k,) for k in rows.ids[kind]])


class History:
    def __init__(self, db, cur, project):
        self.db, self.cur, self.project = db, cur, project
        self.ids = {kind: [] for kind in TABLES}

    def snapshot(self):
        rows = {}
        for kind, (table, key) in TABLES.items():
            self.cur.execute(f"SELECT * FROM {table}")
            rows[kind] = {row[key]: row for row in self.cur.fetchall()}
            assert set(rows[kind]) == set(self.ids[kind])
        return rows

    def call(self, status="COMPLETED", hours=MONTH, *, source="console", host=False, finished=True, result=True):
        key, actor = str(uuid.uuid4()), "synthetic-" + uuid.uuid4().hex[:12]
        request = str(uuid.uuid4())
        if source == "scheduler":
            slot = datetime.now(timezone(timedelta(hours=8))) - timedelta(hours=hours, minutes=2)
            request = f"scheduler:{actor}:{slot.replace(microsecond=0).isoformat()}"
        project = None if host else self.project.project_id
        operation = "customer-service-reply" if host else f"automation.{project}.run"
        identity = f"feishu:{request}" if source == "feishu" else request
        invocation = dict(automation_id=project, automation_generation=1, entrypoint=source, request_id=request,
                          contract_id="synthetic")
        arguments = {"selection": "keep-this-input"}
        digest = canonical_sha256(dict(arguments=arguments, invocation=invocation, actor=actor, preview=None))
        success = status == "COMPLETED"
        response = {"status": "SUCCESS" if success else "FAILED", "data": {"description": DETAIL * 100}}
        self.cur.execute("""INSERT INTO automation_plugin_invocations(
            invocation_id,request_key_sha256,request_sha256,request_id,automation_id,plugin_id,plugin_version,
            generation,operation,source,actor_id,owner_id,status,invocation_json,arguments_json,
            result_json,error_code,error_summary,started_at,finished_at,updated_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                    UTC_TIMESTAMP(6)-INTERVAL %s HOUR-INTERVAL 1 MINUTE,
                    IF(%s,UTC_TIMESTAMP(6)-INTERVAL %s HOUR,NULL),UTC_TIMESTAMP(6)-INTERVAL %s HOUR)""",
            (key, canonical_sha256([source, actor, operation, identity]), digest, request, project,
             None if host else self.project.plugin_id, None if host else "1.0.0", None if host else 1,
             operation, source, actor, str(uuid.uuid4()), status, plugin_json(invocation), plugin_json(arguments),
             plugin_json(response) if result else None, None if success else "ISOLATED_FAILURE",
             None if success else DETAIL, hours, finished, hours, hours))
        self.ids["calls"].append(key)
        return key

    def lease(self, call, outcome="WRITE_VERIFIED", hours=MONTH, *, released=True, metadata=METADATA, digest=None):
        key = str(uuid.uuid4())
        self.cur.execute("""INSERT INTO automation_project_generation_leases(
            lease_id,automation_id,generation,invocation_id,lease_owner,runtime_metadata_json,runtime_metadata_sha256,
            outcome,acquired_at,expires_at,released_at,created_at,updated_at)
            VALUES(%s,%s,1,%s,'agent-runtime',%s,%s,%s,NOW(6)-INTERVAL %s HOUR-INTERVAL 50 SECOND,
                   NOW(6)-INTERVAL %s HOUR+INTERVAL 1 HOUR,IF(%s,NOW(6)-INTERVAL %s HOUR,NULL),
                   NOW(6)-INTERVAL %s HOUR-INTERVAL 50 SECOND,NOW(6)-INTERVAL %s HOUR)""",
            (key, self.project.project_id, call, plugin_json(metadata), digest or plugin_json_digest(metadata),
             outcome, hours, hours, released, hours, hours, hours))
        self.ids["leases"].append(key)
        return key

    def receipt(self, call, lease, outcome="WRITE_VERIFIED", hours=MONTH, *, arrival=False, scan=False):
        request = str(uuid.uuid4())
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"boyi:write-attempt:{lease}:{request}"))
        operation, action = ("network.request", "feishu.sheet.replace") if arrival else ("service.invoke", "replace")
        target, digest = _extract_write_target_ref(
            automation_id=self.project.project_id, operation=operation, action=action, binding="synthetic",
            role="arrival_stats_primary_sheet" if arrival else "__system__", request_id=request,
            arguments={"business_date": "2026-01-01", "records": []},
        )
        self.cur.execute("""INSERT INTO automation_write_attempt_receipts(
            receipt_id,automation_id,generation,lease_id,invocation_id,request_id,operation,action,
            argument_sha256,target_ref_sha256,target_ref_json,outcome,execution_resource_keys_json,
            scan_recovery_payload_json,created_at,updated_at)
            VALUES(%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                   NOW(6)-INTERVAL %s HOUR-INTERVAL 20 SECOND,NOW(6)-INTERVAL %s HOUR)""",
            (key, self.project.project_id, lease, call, request, operation, action, target["content_sha256"], digest,
             plugin_json(target), outcome, plugin_json([["physical-write", "synthetic"]]),
             plugin_json({"synthetic": "scan"}) if scan else None, hours, hours))
        self.ids["receipts"].append(key)
        return key


def _unchanged_except(before, after, expected):
    fields = {"calls": {"result_json", "error_summary"}, "leases": {"runtime_metadata_json"},
              "receipts": {"execution_resource_keys_json"}}
    for kind, rows in before.items():
        changed = {key for key, row in rows.items() if after[kind][key] != row}
        assert changed == expected[kind], kind
        for key in changed:
            old, new = rows[key], after[kind][key]
            assert {name for name in old if old[name] != new[name]} <= fields[kind]
            if kind == "calls":
                assert json.loads(new["result_json"])["history_expired"]
                assert DETAIL not in new["result_json"] and DETAIL not in (new["error_summary"] or "")
            elif kind == "leases":
                assert json.loads(new["runtime_metadata_json"]) == {"retained_from": "generation.execution_metadata"}
            else:
                assert new["execution_resource_keys_json"] is None


def _retry_same_key(app, row):
    repository = PluginInvocationRepository(app.repository)
    service = DirectPluginInvocationService(repository, SimpleNamespace(), None, release_hold_provider=lambda: False)
    retry = dict(row, invocation_id=str(uuid.uuid4()), owner_id=service.owner_id)
    guards = dict(keys=(), admission_guard=lambda _: pytest.fail("re-admitted"),
                  coroutine_factory=lambda: pytest.fail("re-dispatched"))
    original = service._reserve(row=retry, **guards)
    assert original["invocation_id"] == row["invocation_id"] and original["status"] == row["status"]
    assert original["result"]["history_expired"] and not original["running"]
    with pytest.raises(OrchestrationError) as error:
        service._reserve(row=dict(retry, request_sha256=canonical_sha256({"different": True})), **guards)
    assert error.value.code == "IDEMPOTENCY_CONFLICT"
    assert not service.release_counts()


def test_age_cutoffs_apply_once_and_preserve_retry_identity(history):
    h = history
    success = h.call(hours=WEEK, source="scheduler")
    failed = h.call("FAILED", source="feishu")
    cancelled = h.call("CANCELLED")
    unknown = h.call(UNKNOWN)
    verified = h.call()
    good = h.lease(success, "SUCCEEDED", WEEK)
    failed_before = h.lease(failed, "FAILED_BEFORE_WRITE")
    written = h.lease(verified)
    receipt = h.receipt(verified, written)
    skipped = h.receipt(verified, written, "NOT_APPLIED")
    # Unknown outcomes and their recovery evidence outlive the invocation details.
    h.receipt(unknown, h.lease(unknown, UNKNOWN), UNKNOWN, scan=True)
    h.call(hours=WEEK - 1)
    for state in ("FAILED", "CANCELLED", UNKNOWN):
        h.call(state, MONTH - 1)
    h.call(result=False)
    h.lease(h.call(hours=WEEK - 1), "SUCCEEDED", WEEK - 1)
    h.receipt(verified, written, hours=MONTH - 1)
    expected = {"calls": {success, failed, cancelled, unknown, verified},
                "leases": {good, failed_before, written}, "receipts": {receipt, skipped}}
    counts = {kind: len(keys) for kind, keys in expected.items()}
    before = h.snapshot()
    preview = run_retention(h.db)
    assert preview["counts"] == counts
    assert h.snapshot() == before
    report = run_retention(h.db, apply=True)
    assert report["counts"] == counts
    compacted = h.snapshot()
    _unchanged_except(before, compacted, expected)
    for call in (success, failed, unknown):
        _retry_same_key(h.project, before["calls"][call])
    assert run_retention(h.db, apply=True)["counts"] == dict(calls=0, leases=0, receipts=0)
    assert h.snapshot() == compacted


def test_unknown_state_live_siblings_and_arrival_evidence_are_protected(history):
    h = history
    for state in ("STARTING", "RUNNING", "CANCELLING", "FUTURE_STATUS"):
        h.lease(h.call(state))
    h.lease(h.call(finished=False))
    h.call(host=True)
    h.call(source="unreviewed")
    for column in ("plugin_id", "automation_id"):
        h.cur.execute(f"UPDATE automation_plugin_invocations SET {column}='' WHERE invocation_id=%s", (h.call(),))
    for state in ("RUNNING", "VERIFYING"):
        call = h.call()
        h.lease(call, state)
        h.lease(call, "SUCCEEDED")
    h.lease(h.call(), released=False)
    for linked in (True, False):
        for arrival in (True, False):
            call = h.call()
            lease = h.lease(call)
            h.receipt(call, lease)
            h.receipt(call if linked else None, lease, "WRITE_VERIFIED" if arrival else "STARTED", arrival=arrival)
    h.lease(h.call(result=False), metadata={"synthetic": "different snapshot"})
    scan = h.call(result=False)
    h.receipt(scan, h.lease(scan), scan=True)
    before = h.snapshot()
    report = run_retention(h.db, apply=True)
    assert report["counts"] == dict(calls=0, leases=0, receipts=0)
    assert h.snapshot() == before


def test_sql_failure_after_update_rolls_back_whole_batch(history, monkeypatch):
    h = history
    h.call()
    h.call("FAILED")
    original = h.snapshot()
    execute = pymysql.cursors.DictCursor.execute

    def fail_after_update(cursor, query, args=None):
        result = execute(cursor, query, args)
        if cursor.connection is h.db and query.strip().upper().startswith("UPDATE"):
            raise pymysql.OperationalError(2013, "injected failure before commit")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(pymysql.cursors.DictCursor, "execute", fail_after_update)
        with pytest.raises(pymysql.OperationalError, match="injected failure before commit"):
            run_retention(h.db, apply=True)
    assert h.snapshot() == original


def test_corrupt_metadata_digest_is_never_replaced_by_a_reference(history):
    h = history
    h.lease(h.call(result=False), digest="0" * 64)
    original = h.snapshot()
    with pytest.raises(ValueError, match="invalid lease digest"):
        run_retention(h.db, apply=True)
    assert h.snapshot() == original


def test_preview_with_recent_or_missing_observation_and_held_evidence_is_preserved(history):
    h = history
    current, ambiguous, expired, review, scan = [h.call() for _ in range(5)]
    now = datetime.now(timezone.utc)
    for key, observed in ((current, now.isoformat()), (ambiguous, "invalid"),
                          (expired, (now - timedelta(days=8)).isoformat())):
        h.cur.execute("""UPDATE automation_plugin_invocations SET arguments_json=JSON_OBJECT('dry_run',TRUE),
                         result_json=JSON_SET(result_json,'$.meta',JSON_OBJECT('observed_at',%s))
                         WHERE invocation_id=%s""", (observed, key))
    h.cur.execute("""INSERT INTO agent_review_requests(request_id,short_code,kind,status,title,summary,
        capability,plan_json,requester_json,requester_label,expires_at,invocation_id)
        VALUES(%s,'XR0234','synthetic','PENDING','history','fixture','test','{}','{}','test',
               NOW(6)+INTERVAL 1 DAY,%s)""", (str(uuid.uuid4()), review))
    h.cur.execute("""INSERT INTO automation_scan_snapshot_heads(snapshot_date,snapshot_sha256,owner_run_id,
        owner_lease_id,owner_invocation_id) VALUES('2026-01-01',SHA2('test',256),%s,%s,%s)""",
                  (str(uuid.uuid4()), str(uuid.uuid4()), scan))
    before = h.snapshot()
    expected = dict(calls=1, leases=0, receipts=0)
    assert run_retention(h.db)["counts"] == expected
    report = run_retention(h.db, apply=True)
    assert report["counts"] == expected
    _unchanged_except(before, h.snapshot(), {"calls": {expired}, "leases": set(), "receipts": set()})


def test_limited_run_resumes_on_next_pass_across_primary_key_pages(history):
    h = history
    for _ in range(260):
        h.call()
    first = run_retention(h.db, apply=True, limit=1)
    first_count = first["counts"]["calls"]
    assert 0 < first_count <= 128
    second = run_retention(h.db, apply=True)
    assert first_count + second["counts"]["calls"] == 260
    assert all(json.loads(row["result_json"])["history_expired"] for row in h.snapshot()["calls"].values())
    assert run_retention(h.db, apply=True)["counts"] == dict(calls=0, leases=0, receipts=0)
