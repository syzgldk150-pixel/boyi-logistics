"""Release checks count live work without modifying business facts or retry identities."""
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock
import uuid

import pymysql
import pytest

from agent.automation_plugins.broker import _extract_write_target_ref
from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.orchestration.models import OrchestrationError
from agent.release_history import release_generation_ready, release_history
from agent.release_safety import durable_blockers, read_only_session
from scripts import release_history as cli
from shared.automation_project_authorization import AutomationEntrypoint, AutomationProjectInvocation, canonical_sha256
from shared.plugin_invocation_repository import PluginInvocationRepository
from tests.mysql_isolated_fixtures import IsolatedProjectDatabase
from tests.mysql_migrated_database import database  # noqa: F401


MYSQL = pytest.mark.skipif(
    tuple(os.getenv(k) for k in ("RUN_MYSQL_INTEGRATION", "V3_ISOLATED_MYSQL", "AGENT_DB_HOST", "AGENT_DB_PORT"))
    != ("1", "1", "127.0.0.1", "33330"), reason="dedicated loopback MySQL 8 required",
)
UNKNOWN = "WRITE_OUTCOME_UNKNOWN"


def test_unavailable_never_clears_release(monkeypatch, capsys):
    def fail(_):
        raise RuntimeError("simulated private diagnostic")

    monkeypatch.setattr(cli, "connect", fail)
    assert cli.main([]) == 2
    output = capsys.readouterr()
    assert not output.out and output.err == "release_history=unavailable\n"
    with pytest.raises(RuntimeError):
        durable_blockers(lambda: fail(None))


def test_incomplete_or_corrupt_snapshot_cannot_be_read_as_idle():
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    counts = dict(STARTING=0, RUNNING=0, CANCELLING=0, VERIFYING=0, STARTED=0, MISSING_END=0, UNRECOGNIZED=0)
    rows = [dict(counts, domain=domain) for domain in ("invocation_rows", "execution_leases", "external_writes")]
    for invalid in ([], rows[:-1], rows + rows[:1], [*rows[:-1], dict(rows[-1], STARTED=-1)],
                    [*rows[:-1], dict(rows[-1], STARTED=None)]):
        cursor.fetchall.return_value = invalid
        with pytest.raises(RuntimeError):
            release_history(lambda: connection)


def test_prepared_history_rejects_unverified_tree_before_database(monkeypatch, capsys):
    monkeypatch.setattr(cli, "connect", lambda *_: pytest.fail("unexpected database call"))
    assert cli.main(["--prepared-sha", "a" * 40]) == 2
    assert capsys.readouterr().err == "release_history=unavailable\n"


def _lease(cur, project, identifier, *, outcome=UNKNOWN):
    lease = str(uuid.uuid4())
    cur.execute("""
        INSERT INTO automation_project_generation_leases(
            lease_id,automation_id,generation,invocation_id,lease_owner,runtime_metadata_json,
            runtime_metadata_sha256,outcome,acquired_at,expires_at,released_at)
        VALUES(%s,%s,1,%s,'agent-runtime','{}',REPEAT('0',64),%s,NOW(6),NOW(6)+INTERVAL 1 HOUR,NOW(6))
    """, (lease, project.project_id, identifier, outcome))
    return lease


def _receipt(cur, project, identifier, lease, *, operation="storage.kv", action="put", outcome=UNKNOWN,
             arguments=None, binding="isolated"):
    request = str(uuid.uuid4())
    target, digest = _extract_write_target_ref(
        automation_id=project.project_id, operation=operation, action=action, role="__system__",
        binding=binding, request_id=request, arguments={"key": "example", "value": 1} if arguments is None else arguments,
    )
    receipt = str(uuid.uuid5(uuid.NAMESPACE_URL, f"boyi:write-attempt:{lease}:{request}"))
    cur.execute("""
        INSERT INTO automation_write_attempt_receipts(
            receipt_id,automation_id,generation,lease_id,invocation_id,request_id,operation,action,
            argument_sha256,target_ref_sha256,target_ref_json,outcome,created_at,updated_at)
        VALUES(%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW(6),NOW(6))
    """, (receipt, project.project_id, lease, identifier, request, operation, action, target["content_sha256"],
          digest, json.dumps(target), outcome))
    return receipt


def _direct_call(cur, project, direct, source, *, notify=False):
    actor = "isolated_schedule" if source == "scheduler" else "isolated-admin"
    slot = datetime.now(timezone(timedelta(hours=8))).replace(microsecond=0) - timedelta(minutes=1)
    request = f"scheduler:{actor}:{slot.isoformat()}" if source == "scheduler" else str(uuid.uuid4())
    invocation = AutomationProjectInvocation(
        project.project_id, 1, AutomationEntrypoint(source), "isolated", canonical_sha256({"source": source}),
        1, 1, request,
    )
    operation = f"automation.{project.project_id}.run"
    row = direct._row(operation=operation, source=source, actor_id=actor, request_id=request,
                      request_key=request, arguments={})
    assert row["request_key_sha256"] == canonical_sha256([source, actor, operation, request])
    row.update(automation_id=project.project_id, plugin_id=project.plugin_id, plugin_version="1.0.0",
               generation=1, status="STARTING", invocation_json=invocation.to_dict(),
               request_sha256=canonical_sha256(dict(arguments={}, invocation=invocation.to_dict(),
                                                   actor=actor, preview=None)))
    direct.repository.create(row)
    identifier = row["invocation_id"]
    direct.repository.update(identifier, status="RUNNING")
    lease = _lease(cur, project, identifier)
    receipts = [
        _receipt(cur, project, identifier, lease, operation="service.invoke", action=action, binding=None,
                 arguments={"batch_id": str(uuid.uuid4()), "records": []})
        for action in ("replace", "notify" if notify else "replace")
    ]
    cur.execute("UPDATE automation_project_generation_leases SET released_at=NOW(6) WHERE lease_id=%s", (lease,))
    direct.repository.update(identifier, status=UNKNOWN, error_code=UNKNOWN,
                             result={"error": {"code": UNKNOWN, "original_error_code": "SOURCE_READ_FAILED"}})
    return row, lease, receipts


def test_only_an_idle_generation_with_no_other_fault_can_proceed():
    health = dict(healthy=False, project_count=1, committed_count=1, active_lease_count=0,
                  blocked_projects={"synthetic": [UNKNOWN]})
    assert release_generation_ready(health)
    assert release_generation_ready(dict(health, healthy=True, blocked_projects={}))
    for invalid in (
        None, {}, dict(health, active_lease_count=1), dict(health, blocked_projects={}),
        dict(health, blocked_projects={"synthetic": ["DRIFT"]}),
        dict(health, blocked_projects={"synthetic": [UNKNOWN, "DRIFT"]}),
        dict(health, healthy=True, active_lease_count=1),
    ):
        assert not release_generation_ready(invalid), invalid


def _snapshot(cur):
    facts = []
    for table, key in (("automation_plugin_invocations", "invocation_id"),
                       ("automation_project_generation_leases", "lease_id"),
                       ("automation_write_attempt_receipts", "receipt_id")):
        cur.execute(f"SELECT * FROM {table} ORDER BY {key}")
        facts.append(cur.fetchall())
    return facts


def _assert_retries_read_existing_results(repository, rows):
    restarted = DirectPluginInvocationService(repository, SimpleNamespace(), None, release_hold_provider=lambda: False)
    repository.close_interrupted(restarted.owner_id)
    for row in rows:
        retry = dict(row, invocation_id=str(uuid.uuid4()), owner_id=restarted.owner_id)
        guards = dict(keys=(), admission_guard=lambda _: pytest.fail("re-admitted"),
                      coroutine_factory=lambda: pytest.fail("re-dispatched"))
        original = restarted._reserve(row=retry, **guards)
        assert original["invocation_id"] == row["invocation_id"]
        assert original["status"] == UNKNOWN and not original["running"] and not original["success"]
        with pytest.raises(OrchestrationError) as error:
            restarted._reserve(row=dict(retry, request_sha256=canonical_sha256({"changed": True})), **guards)
        assert error.value.code == "IDEMPOTENCY_CONFLICT"
    assert not restarted.release_counts()


@MYSQL
def test_each_lifecycle_ends_immediately_without_erasing_failure_or_replaying(database, monkeypatch, capsys):
    db = database
    assert (db.host, db.port) == ("127.0.0.1", 33330)
    project = IsolatedProjectDatabase(db)
    repository = PluginInvocationRepository(project.repository)
    direct = DirectPluginInvocationService(repository, SimpleNamespace(), None, release_hold_provider=lambda: False)
    monkeypatch.setenv("AGENT_DB_NAME", db.database)

    def connect():
        return pymysql.connect(host=db.host, port=db.port, user=db.user, password=db.password,
                               database=db.database, cursorclass=pymysql.cursors.DictCursor, charset="utf8mb4")

    def pool():
        return read_only_session(connect())

    def check(**expected):
        assert release_history(pool) == {"blockers": expected}
        assert durable_blockers(pool) == expected

    check()
    with db._connection(autocommit=True) as conn, conn.cursor() as cur:
        scheduler, lease, receipts = _direct_call(cur, project, direct, "scheduler", notify=True)
        console, _, _ = _direct_call(cur, project, direct, "console")
        # No project activation, known action, invocation link or matching payload is required.
        orphan = _lease(cur, project, None)
        _receipt(cur, project, None, orphan, operation="private-service", action="private-action")
        before = _snapshot(cur)
        assert [len(rows) for rows in before] == [2, 3, 5]
        assert all(row["error_code"] == UNKNOWN for row in before[0])
        assert any(row["action"] == "notify" and row["outcome"] == UNKNOWN for row in before[2])
        check()
        capsys.readouterr()
        assert cli.main([]) == 0
        assert json.loads(capsys.readouterr().out) == {"blockers": {}}
        assert cli.main(["--breakdown"]) == 0
        assert json.loads(capsys.readouterr().out) == {"blockers": {}, "breakdown": []}
        _assert_retries_read_existing_results(repository, (scheduler, console))
        assert _snapshot(cur) == before

        call = scheduler["invocation_id"]
        for status in ("STARTING", "RUNNING", "CANCELLING", "FUTURE_STATE"):
            cur.execute("UPDATE automation_plugin_invocations SET status=%s WHERE invocation_id=%s", (status, call))
            check(invocation_rows=1)  # Even a stale finish timestamp cannot hide an active status.
        cur.execute("UPDATE automation_plugin_invocations SET status='FAILED',finished_at=NULL WHERE invocation_id=%s",
                    (call,))
        check(invocation_rows=1)
        cur.execute("UPDATE automation_plugin_invocations SET finished_at=UTC_TIMESTAMP(6) WHERE invocation_id=%s", (call,))
        check()  # No waiting period after failure and no project correlation.

        for outcome in ("RUNNING", "VERIFYING"):
            cur.execute("UPDATE automation_project_generation_leases SET outcome=%s WHERE lease_id=%s", (outcome, lease))
            check(execution_leases=1)
        cur.execute("UPDATE automation_project_generation_leases SET outcome=%s,released_at=NULL WHERE lease_id=%s",
                    (UNKNOWN, lease))
        check(execution_leases=1)
        cur.execute("UPDATE automation_project_generation_leases SET released_at=NOW(6) WHERE lease_id=%s", (lease,))
        check()
        cur.execute("UPDATE automation_write_attempt_receipts SET outcome='STARTED' WHERE lease_id=%s", (lease,))
        check(external_writes=2)

        # Each table counts its own work exactly once, even for a shared invocation.
        cur.execute("UPDATE automation_plugin_invocations SET finished_at=NULL WHERE invocation_id=%s", (call,))
        cur.execute("UPDATE automation_project_generation_leases SET released_at=NULL WHERE lease_id=%s", (orphan,))
        expected = dict(invocation_rows=1, execution_leases=1, external_writes=2)
        check(**expected)
        assert cli.main([]) == 1
        assert json.loads(capsys.readouterr().out) == {"blockers": expected}
        assert cli.main(["--breakdown"]) == 1
        output = capsys.readouterr().out
        report = json.loads(output)
        assert report == release_history(pool, breakdown=True)
        assert report["blockers"] == expected
        assert sorted(report["breakdown"], key=lambda row: row["domain"]) == [
            dict(domain="execution_leases", state="MISSING_END", count=1),
            dict(domain="external_writes", state="STARTED", count=2),
            dict(domain="invocation_rows", state="MISSING_END", count=1),
        ]
        assert all(value not in output for value in (
            project.project_id, project.plugin_id, scheduler["actor_id"], call, orphan, lease, *receipts,
            "private-service", "private-action", "notify", "replace",
        ))
        cur.execute("UPDATE automation_plugin_invocations SET finished_at=UTC_TIMESTAMP(6) WHERE invocation_id=%s", (call,))
        cur.execute("UPDATE automation_project_generation_leases SET released_at=NOW(6) WHERE lease_id=%s", (orphan,))
        cur.execute("UPDATE automation_write_attempt_receipts SET outcome=%s WHERE lease_id=%s", (UNKNOWN, lease))
        check()

    def future_pool():
        # Session-local projections model new statuses without changing the real schema's CHECK or ENUM.
        connection = connect()
        try:
            with connection.cursor() as cur:
                cur.execute("""CREATE TEMPORARY TABLE automation_project_generation_leases
                    AS SELECT 'FUTURE_LEASE' AS outcome, NOW(6) AS released_at""")
                cur.execute("""CREATE TEMPORARY TABLE automation_write_attempt_receipts
                    AS SELECT 'FUTURE_RECEIPT' AS outcome""")
            connection.commit()
            return read_only_session(connection)
        except BaseException:
            connection.close()
            raise

    assert durable_blockers(future_pool) == {"execution_leases": 1, "external_writes": 1}
    future = release_history(future_pool, breakdown=True)
    assert sorted(future["breakdown"], key=lambda row: row["domain"]) == [
        dict(domain="execution_leases", state="UNRECOGNIZED", count=1),
        dict(domain="external_writes", state="UNRECOGNIZED", count=1),
    ]
    check()
