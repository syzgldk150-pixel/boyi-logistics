"""Read-only preflight and durable Direct execution evidence for managed releases."""
from __future__ import annotations

import hashlib
import json
from contextlib import closing


def read_only_session(connection):
    """Use a session default so commits, rollbacks and subsequent transactions stay read-only."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION TRANSACTION READ ONLY")
            cursor.execute("SELECT @@session.transaction_read_only AS read_only")
            row = cursor.fetchone()
            if (row.get("read_only") if isinstance(row, dict) else row[0]) != 1:
                raise RuntimeError("Agent prewarm cannot verify read-only transaction mode")
        connection.rollback()
        return connection
    except BaseException:
        connection.close()
        raise


# One snapshot, one round trip. Digest only configuration, never progress/last-run
# fields. Hash JSON in MySQL to avoid transferring resource or invocation payloads.
_CONFIG = (
    ("automation_projects", "automation_id,plugin_id,plugin_version,enabled,state,target_generation,"
     "committed_generation,reconcile_state,record_version"),
    ("automation_project_configs", "automation_id,config_version,configured,config_sha256,"
     "account_bindings_sha256,resource_bindings_sha256,enabled_entrypoints_sha256,desired_schedule_sha256,"
     "compiled_invocations_sha256,device_binding_sha256"),
    ("automation_project_policies", "automation_id,project_generation,mode,contract_hash,version"),
    ("automation_project_generations", "automation_id,generation,state,record_version,snapshot_sha256"),
    ("automation_project_generation_transitions", "automation_id,generation,phase,transition_token"),
    ("automation_project_generation_effects", "automation_id,generation,effect_id,state,record_version,evidence_sha256"),
    ("automation_project_generation_coeffects", "automation_id,generation,coeffect_kind,coeffect_key,revision,ready,"
     "observation_sha256"),
    ("automation_plugin_packages", "plugin_id,latest_version,state,record_version"),
    ("automation_plugin_versions", "plugin_id,version,package_sha256,manifest_sha256,runtime_sha256,state"),
    ("scheduled_tasks", "id,automation_id,automation_generation,configuration_version,enabled,tool_name,"
     "tool_params,cron_expression"),
    ("workflow_resources", "resource_key,configuration_version,config_sha256,config_json"),
    ("llm_config_versions WHERE status='active'", "id,provider,model_id"),
)
_SNAPSHOT = " UNION ALL ".join(
    f"SELECT SHA2(JSON_ARRAY({index},{columns}),256) AS fingerprint FROM {table}"
    for index, (table, columns) in enumerate(_CONFIG)
)


def configuration_snapshot(pool, account_manager) -> str:
    with closing(pool()) as conn, conn.cursor() as cursor:
        cursor.execute(_SNAPSHOT)
        hashes = sorted(row["fingerprint"] for row in cursor.fetchall())
        conn.rollback()
    accounts = account_manager.list_accounts(include_status=False, validate=False)
    return hashlib.sha256(json.dumps([hashes, accounts], sort_keys=True, default=str).encode()).hexdigest()


def durable_blockers(pool) -> dict[str, int]:
    with closing(pool()) as conn, conn.cursor() as cursor:
        cursor.execute("""
            SELECT (SELECT COUNT(*) FROM automation_plugin_invocations
                    WHERE status IN ('STARTING','RUNNING','CANCELLING','WRITE_OUTCOME_UNKNOWN')) AS invocation_rows,
                   (SELECT COUNT(*) FROM automation_project_generation_leases
                    WHERE outcome IN ('RUNNING','VERIFYING','WRITE_OUTCOME_UNKNOWN')) AS execution_leases,
                   (SELECT COUNT(*) FROM automation_write_attempt_receipts
                    WHERE outcome IN ('STARTED','WRITE_OUTCOME_UNKNOWN')) AS external_writes
        """)
        row = cursor.fetchone()
        conn.rollback()
    return {name: int(row[name]) for name in ("invocation_rows", "execution_leases", "external_writes")
            if int(row[name])}
