"""Use the same migrated MySQL schema as the V3 ownership transfer drills."""
import json
import os
import uuid

import pymysql
import pytest

from agent.automation_plugins.broker import _extract_write_target_ref
from agent.release_history import _EVIDENCE, _breakdown_key, _category, release_history
from agent.release_safety import durable_blockers, read_only_session
from scripts import release_history as cli
from tests.mysql_isolated_fixtures import IsolatedProjectDatabase
from tests.mysql_migrated_database import database  # noqa: F401


MYSQL = pytest.mark.skipif(
    tuple(os.getenv(k) for k in ("RUN_MYSQL_INTEGRATION", "V3_ISOLATED_MYSQL", "AGENT_DB_HOST", "AGENT_DB_PORT"))
    != ("1", "1", "127.0.0.1", "33330"), reason="dedicated loopback MySQL 8 required",
)
UNKNOWN = "WRITE_OUTCOME_UNKNOWN"


def test_audit_rules_match_the_current_business_boundaries(monkeypatch):
    from agent.automation_plugins.host_capability_registry import (
        CapabilityEffect, HOST_CAPABILITY_API_VERSION, default_host_capability_registry,
    )
    from agent.tms_runtime.driver_delivery import spool
    from shared.driver_dispatch import DriverError

    descriptor = default_host_capability_registry().resolve(
        api_version=HOST_CAPABILITY_API_VERSION, capability="storage.kv", action="put",
    )
    assert descriptor.governance.effect is CapabilityEffect.INTERNAL_WRITE
    monkeypatch.delenv("BOYI_DRIVER_PRINT_HOST", raising=False)
    with pytest.raises(DriverError, match="^门店打印服务未配置$"):
        spool(object(), ())  # No browser or external printer available.


def test_breakdown_does_not_expose_custom_names_or_repeat_an_action():
    row = dict(plugin_id="private-plugin", generation_scope="historical", external_writes=3,
               actions=[["service.invoke", "receive"], ["service.invoke", "receive"], ["private", "private"]])
    assert _breakdown_key(row, "unresolved_external", frozenset()) == (
        "unresolved_external", "other_plugin", "historical", ("other", "service.invoke.receive"),
    )
    with pytest.raises(RuntimeError, match="receipt count mismatch"):
        _breakdown_key(dict(row, external_writes=4), "unresolved_external", frozenset())


def test_unavailable_never_clears_release(monkeypatch, capsys):
    def fail(_):
        raise RuntimeError("simulated private diagnostic")

    monkeypatch.setattr(cli, "connect", fail)
    assert cli.main([]) == 2
    output = capsys.readouterr()
    assert not output.out and output.err == "release_history=unavailable\n"
    with pytest.raises(RuntimeError):
        durable_blockers(lambda: fail(None))


def _invocation(cur, project, *, status=UNKNOWN, print_id=None):
    identifier = str(uuid.uuid4())
    request = str(uuid.uuid4())
    code = UNKNOWN
    arguments, response = {}, {"error": {"original_error_code": "SOURCE_READ_FAILED"}}
    operation, actor = "synthetic.run", "isolated"
    app, plugin, generation = project.project_id, project.plugin_id, 1
    if print_id is not None:
        request = str(uuid.uuid5(uuid.NAMESPACE_URL, f"driver/print/{print_id}"))
        code = "BUSINESS_VERIFICATION_FAILED"
        arguments = {"task": str(print_id), "tracking_number": "SIMULATED"}
        response = {"state": "failed", "verified": False, "reason": "门店打印服务未配置"}
        operation, actor = "driver-print", "driver:7"
        app = plugin = generation = None
    cur.execute("""
        INSERT INTO automation_plugin_invocations(
            invocation_id, request_key_sha256, request_sha256, request_id, automation_id, plugin_id,
            plugin_version, generation, operation, source, actor_id, owner_id, status, invocation_json, arguments_json,
            result_json, error_code, started_at, finished_at, updated_at)
        VALUES (%s,SHA2(%s,256),REPEAT('0',64),%s,%s,%s,%s,%s,%s,'console',%s,%s,%s,'{}',%s,%s,%s,
                UTC_TIMESTAMP(6),UTC_TIMESTAMP(6),UTC_TIMESTAMP(6))
    """, (identifier, request, request, app, plugin, "1.0.0" if plugin else None, generation,
          operation, actor, str(uuid.uuid4()), status,
          json.dumps(arguments), json.dumps(response), code))
    return identifier


def _lease(cur, project, identifier, *, outcome=UNKNOWN):
    lease = str(uuid.uuid4())
    cur.execute("""
        INSERT INTO automation_project_generation_leases(
            lease_id,automation_id,generation,invocation_id,lease_owner,runtime_metadata_json,
            runtime_metadata_sha256,outcome,acquired_at,expires_at,released_at)
        VALUES(%s,%s,1,%s,'agent-runtime','{}',REPEAT('0',64),%s,NOW(6),NOW(6)+INTERVAL 1 HOUR,NOW(6))
    """, (lease, project.project_id, identifier, outcome))
    return lease


def _receipt(cur, project, identifier, lease, *, operation="storage.kv", action="put", outcome=UNKNOWN):
    request = str(uuid.uuid4())
    target, digest = _extract_write_target_ref(
        automation_id=project.project_id, operation=operation, action=action, role="__system__",
        binding="isolated", request_id=request, arguments={"key": "example", "value": 1},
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


@MYSQL
def test_mixed_history_is_counted_once_and_only_proven_cases_are_audit(database, monkeypatch, capsys):
    assert (database.host, database.port) == ("127.0.0.1", 33330)
    project = IsolatedProjectDatabase(database)

    def pool():
        return read_only_session(pymysql.connect(
            host=database.host, port=database.port, user=database.user, password=database.password,
            database=database.database, cursorclass=pymysql.cursors.DictCursor, charset="utf8mb4",
        ))

    assert not durable_blockers(pool)
    with database._connection(autocommit=True) as conn, conn.cursor() as cur:
        internal = _invocation(cur, project)
        lease = _lease(cur, project, internal)
        receipt = _receipt(cur, project, internal, lease)
        cur.execute("""INSERT INTO driver_print_jobs(request_id, tracking_number, driver_id, revision,
            reprint, state, reason) VALUES(%s,'SIMULATED',7,1,0,'failed','门店打印服务未配置')""",
                    (uuid.uuid4().hex,))
        job_id = cur.lastrowid
        direct = _invocation(cur, project, print_id=job_id)
        audit_only = release_history(pool)
        assert audit_only["categories"]["audit_internal_kv"] == audit_only["categories"]["audit_print_not_started"] == 1
        assert audit_only["unique_invocations"] == 2 and audit_only["categories"]["active"] == 0
        assert not durable_blockers(pool)
        monkeypatch.setenv("AGENT_DB_NAME", database.database)
        capsys.readouterr()
        assert cli.main([]) == 0
        assert json.loads(capsys.readouterr().out) == audit_only

        # A single contradicting piece of evidence must prevent discharge.
        for table, key, value, assignment in (
            ("driver_print_jobs", "id", job_id, "state='sending'"),
            ("driver_print_jobs", "id", job_id, "reason='unconfirmed'"),
            ("automation_plugin_invocations", "invocation_id", direct, "request_id='wrong'"),
            ("automation_plugin_invocations", "invocation_id", direct, "actor_id='driver:8'"),
            ("automation_plugin_invocations", "invocation_id", direct, "result_json='{}'"),
            ("automation_plugin_invocations", "invocation_id", internal, "finished_at=NULL"),
            ("automation_plugin_invocations", "invocation_id", internal, "generation=2"),
            ("automation_plugin_invocations", "invocation_id", internal, "plugin_version='2.0.0'"),
            ("automation_plugin_invocations", "invocation_id", internal, "error_code='SERVICE_INTERRUPTED'"),
            ("automation_project_generation_leases", "lease_id", lease, "released_at=NULL"),
            ("automation_write_attempt_receipts", "receipt_id", receipt, "target_ref_sha256=REPEAT('0',64)"),
            ("automation_write_attempt_receipts", "receipt_id", receipt, "operation='storage.KV'"),
            ("automation_write_attempt_receipts", "receipt_id", receipt, "invocation_id=NULL"),
        ):
            conn.begin()
            cur.execute(f"UPDATE {table} SET {assignment} WHERE {key}=%s", (value,))
            # Read this transaction's own changes without modifying the committed fixture.
            cur.execute(_EVIDENCE)
            categories = [_category(row) for row in cur.fetchall()]
            conn.rollback()
            assert any(not name.startswith("audit_") for name in categories), assignment

        external = _invocation(cur, project)
        second = _lease(cur, project, external)
        _receipt(cur, project, external, second)
        _receipt(cur, project, external, second, operation="service.invoke", action="receive")
        orphan = _invocation(cur, project, status="FAILED")
        _lease(cur, project, orphan)
        _invocation(cur, project, status="CANCELLING")
        _lease(cur, project, None)
        mixed = release_history(pool)
        assert mixed["unique_invocations"] == 5 and mixed["unlinked_rows"] == 1
        assert mixed["observed"] == dict(invocation_rows=4, execution_leases=4, external_writes=3)
        assert mixed["categories"] == dict(audit_internal_kv=1, audit_print_not_started=1,
                                           unresolved_external=1, unresolved_evidence=1,
                                           missing_invocation=1, active=1)
        assert mixed["blockers"] == dict(invocation_rows=2, execution_leases=3, external_writes=2)
        assert durable_blockers(pool) == mixed["blockers"]
        assert cli.main([]) == 1
        text = capsys.readouterr().out
        assert json.loads(text) == mixed
        assert all(v not in text for v in (internal, external, receipt, lease, "SIMULATED"))
        assert cli.main(["--breakdown"]) == 1
        summary = json.loads(capsys.readouterr().out)
        groups = summary.pop("breakdown")
        assert summary == mixed
        assert sum(g["unique_invocations"] for g in groups) == 3
        assert sum(g["unlinked_rows"] for g in groups) == 1
        assert sum(g["external_writes"] for g in groups) == 2
        [entry] = [g for g in groups if g["category"] == "unresolved_external"]
        assert entry["actions"] == ["service.invoke.receive", "storage.kv.put"]
        assert entry["source"] == "other_plugin" and entry["unique_invocations"] == 1
        assert not any(k in json.dumps(groups) for k in (project.project_id, project.plugin_id, internal, external))
        # Hidden siblings count even when their own status is terminal. A
        # receipt attached through the lease only must not escape this check.
        _receipt(cur, project, None, lease, operation="service.invoke", action="receive", outcome="WRITE_VERIFIED")
        assert release_history(pool)["categories"]["audit_internal_kv"] == 0
        _lease(cur, project, direct, outcome="FAILED_BEFORE_WRITE")
        assert release_history(pool)["categories"]["audit_print_not_started"] == 0
        cur.execute("SELECT status FROM automation_plugin_invocations WHERE invocation_id=%s", (internal,))
        assert cur.fetchone()["status"] == UNKNOWN
        cur.execute("SELECT outcome FROM automation_write_attempt_receipts WHERE receipt_id=%s", (receipt,))
        assert cur.fetchone()["outcome"] == UNKNOWN
