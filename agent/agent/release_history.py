"""Classify durable release evidence without reconciling or replaying business writes."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import hashlib
import json
import uuid

from agent.automation_plugins.service_v2_contract import SYSTEM_CAPABILITY_ROLE
from shared.orchestration_repository_support import _json_hash

# One InnoDB statement snapshot. Count each table before joining: several receipts
# may belong to a single lease. Nullable legacy references stay in the totals.
# The only JSON returned is a candidate KV receipt's payload-free locator.
_CALLS = """
WITH markers AS (
    SELECT invocation_id, 1 AS n_i, 0 AS n_l, 0 AS n_r,
           status IN ('STARTING','RUNNING','CANCELLING') AS live, 0 AS external_attempt
    FROM automation_plugin_invocations
    WHERE status NOT IN ('COMPLETED','FAILED','CANCELLED') OR finished_at IS NULL
    UNION ALL
    SELECT invocation_id, 0, 1, 0, outcome IN ('RUNNING','VERIFYING'), 0
    FROM automation_project_generation_leases
    WHERE outcome NOT IN ('SUCCEEDED','FAILED_BEFORE_WRITE','WRITE_VERIFIED') OR released_at IS NULL
    UNION ALL
    SELECT invocation_id, 0, 0, 1, outcome='STARTED',
           NOT (BINARY operation='storage.kv' AND BINARY action='put')
    FROM automation_write_attempt_receipts
    WHERE outcome IN ('STARTED','WRITE_OUTCOME_UNKNOWN')
), calls AS (
    SELECT invocation_id, SUM(n_i) AS invocation_rows, SUM(n_l) AS execution_leases,
           SUM(n_r) AS external_writes, MAX(live) AS live, MAX(external_attempt) AS external_attempt
    FROM markers GROUP BY invocation_id
), internal_only AS (
    SELECT i.invocation_id, i.automation_id, l.lease_id, r.receipt_id, r.request_id,
           r.target_ref_json, r.target_ref_sha256, r.argument_sha256
    FROM calls c
    STRAIGHT_JOIN automation_plugin_invocations i ON i.invocation_id=c.invocation_id
    STRAIGHT_JOIN automation_project_generations g ON g.automation_id=i.automation_id AND g.generation=i.generation
    STRAIGHT_JOIN automation_project_generation_leases l ON l.invocation_id=i.invocation_id
    STRAIGHT_JOIN automation_write_attempt_receipts r ON r.lease_id=l.lease_id
    WHERE c.invocation_rows=1 AND c.execution_leases=1 AND c.external_writes=1
      AND NOT c.live AND NOT c.external_attempt
      AND BINARY i.status='WRITE_OUTCOME_UNKNOWN' AND i.finished_at>=i.started_at
      AND BINARY i.error_code='WRITE_OUTCOME_UNKNOWN'
      AND BINARY i.result_json->>'$.error.original_error_code'='SOURCE_READ_FAILED'
      AND i.plugin_id<>'' AND i.automation_id<>'' AND i.generation>0
      AND BINARY i.automation_id=BINARY g.automation_id AND BINARY g.runtime_model='SERVICE_V2'
      AND BINARY i.plugin_id=BINARY g.plugin_id AND BINARY i.plugin_version=BINARY g.plugin_version
      AND BINARY i.invocation_id=BINARY l.invocation_id AND BINARY l.invocation_id=BINARY r.invocation_id
      AND BINARY l.lease_id=BINARY r.lease_id
      AND BINARY i.automation_id=BINARY l.automation_id AND BINARY i.automation_id=BINARY r.automation_id
      AND i.generation=l.generation AND i.generation=r.generation
      AND BINARY l.outcome='WRITE_OUTCOME_UNKNOWN' AND l.released_at>=l.acquired_at
      AND BINARY r.outcome='WRITE_OUTCOME_UNKNOWN' AND r.legacy_scope_quarantined_at IS NULL
      AND BINARY r.operation='storage.kv' AND BINARY r.action='put'
      AND NOT EXISTS (SELECT 1 FROM automation_project_generation_leases x
                      WHERE x.invocation_id=i.invocation_id AND x.lease_id<>l.lease_id)
      AND NOT EXISTS (SELECT 1 FROM automation_write_attempt_receipts x
                      WHERE x.invocation_id=i.invocation_id AND x.receipt_id<>r.receipt_id)
      AND NOT EXISTS (SELECT 1 FROM automation_write_attempt_receipts x
                      WHERE x.lease_id=l.lease_id AND x.receipt_id<>r.receipt_id)
), print_refused AS (
    SELECT i.invocation_id, i.request_id, j.id AS job_id
    FROM calls c
    STRAIGHT_JOIN automation_plugin_invocations i ON i.invocation_id=c.invocation_id
    STRAIGHT_JOIN driver_print_jobs j ON j.id=CAST(i.arguments_json->>'$.task' AS UNSIGNED)
    WHERE c.invocation_rows=1 AND NOT c.live AND c.execution_leases=0 AND c.external_writes=0
      AND BINARY i.status='WRITE_OUTCOME_UNKNOWN' AND i.finished_at>=i.started_at
      AND BINARY i.error_code='BUSINESS_VERIFICATION_FAILED'
      AND i.plugin_id IS NULL AND i.automation_id IS NULL AND i.generation IS NULL
      AND BINARY i.operation='driver-print' AND BINARY i.source='console'
      AND j.id>0 AND j.driver_id>0 AND j.tracking_number<>''
      AND BINARY i.actor_id=BINARY CONCAT('driver:', j.driver_id)
      AND BINARY i.arguments_json->>'$.task'=BINARY CAST(j.id AS CHAR)
      AND BINARY i.arguments_json->>'$.tracking_number'=BINARY j.tracking_number
      AND BINARY j.state='failed' AND BINARY i.result_json->>'$.state'='failed'
      AND JSON_TYPE(i.result_json->'$.verified')='BOOLEAN' AND i.result_json->>'$.verified'='false'
      AND BINARY j.reason=BINARY '门店打印服务未配置' AND BINARY i.result_json->>'$.reason'=BINARY j.reason
      AND NOT EXISTS (SELECT 1 FROM automation_project_generation_leases x WHERE x.invocation_id=i.invocation_id)
      AND NOT EXISTS (SELECT 1 FROM automation_write_attempt_receipts x WHERE x.invocation_id=i.invocation_id)
)
"""
_SELECT = """
SELECT /*+ MAX_EXECUTION_TIME(3000) */
       c.invocation_rows, c.execution_leases, c.external_writes, c.live, c.external_attempt,
       NULLIF(TRIM(c.invocation_id),'') IS NOT NULL AS linked,
       k.automation_id, k.lease_id, k.receipt_id, k.request_id, k.target_ref_json,
       k.target_ref_sha256, k.argument_sha256, p.job_id, p.request_id AS print_request
"""
_FROM = """
FROM calls c
LEFT JOIN internal_only k ON k.invocation_id=c.invocation_id
LEFT JOIN print_refused p ON p.invocation_id=c.invocation_id
"""
_EVIDENCE = _CALLS + _SELECT + _FROM
_COUNT_KEYS = ("invocation_rows", "execution_leases", "external_writes")


# Only the explicit inventory path looks up current routing or aggregates
# actions. One set of actions per invocation, never a count per join pair.
_INVENTORY = _CALLS + """
, attempts AS (
    SELECT invocation_id, JSON_ARRAYAGG(JSON_ARRAY(operation, action)) AS actions
    FROM automation_write_attempt_receipts
    WHERE outcome IN ('STARTED','WRITE_OUTCOME_UNKNOWN')
    GROUP BY invocation_id
)
""" + _SELECT + """
     , i.plugin_id, i.operation, a.actions,
       CASE
         WHEN i.invocation_id IS NULL THEN 'unlinked'
         WHEN i.plugin_id IS NULL AND i.automation_id IS NULL AND i.generation IS NULL THEN 'host'
         WHEN i.generation IS NULL OR project.committed_generation IS NULL OR g.generation IS NULL
           OR NOT (BINARY i.plugin_id <=> BINARY g.plugin_id)
           OR NOT (BINARY i.plugin_version <=> BINARY g.plugin_version) THEN 'unresolved'
         WHEN i.generation=project.committed_generation THEN 'current'
         WHEN i.generation<project.committed_generation THEN 'historical'
         ELSE 'uncommitted'
       END AS generation_scope
""" + _FROM + """
LEFT JOIN automation_plugin_invocations i ON i.invocation_id=c.invocation_id
LEFT JOIN automation_projects project ON project.automation_id=i.automation_id
LEFT JOIN automation_project_generations g ON g.automation_id=i.automation_id AND g.generation=i.generation
LEFT JOIN attempts a ON a.invocation_id <=> c.invocation_id
"""

# Values from business data must never become output labels. This is a display
# allowlist, not an extension of the evidence accepted by the release gate.
_HOST_OPERATIONS = frozenset({
    "customer-service-process", "customer-service-reply", "receipts-audit", "driver-print", "driver-proof",
})
_ACTIONS = {
    "storage.kv": {"put"},
    "browser.session": {"ronghui.clock.submit"},
    "service.invoke": {
        "acquire", "clear_sheet", "commit", "delete_records", "event_upsert", "finish_run",
        "notify", "notify_wechat", "persist_snapshot", "problem_create", "receive", "release",
        "replace", "replace_date", "replace_rows", "scan_cleanup", "scan_replace", "snapshot_replace",
        "split_pending_refresh", "start_run", "submit", "waybill_replace", "write_records",
        "write_sheet", "write_sheet_format",
    },
}


def _breakdown_key(row, category, allowed_plugins):
    if row["generation_scope"] == "host":
        op = row["operation"]
        source = "host." + (op if op in _HOST_OPERATIONS else "other")
    else:
        source = row["plugin_id"] if row["plugin_id"] in allowed_plugins else "other_plugin"
    attempts = row["actions"]
    if isinstance(attempts, (str, bytes)):
        attempts = json.loads(attempts)
    if len(attempts or ()) != row["external_writes"]:
        raise RuntimeError("release history receipt count mismatch")
    actions = {
        f"{op}.{action}" if action in _ACTIONS.get(op, ()) else "other"
        for op, action in attempts or ()
    }
    return category, source, row["generation_scope"], tuple(sorted(actions))


def _verified_locator(row):
    """Check the same deterministic identity and digest the Broker stored before its write."""
    locator = row["target_ref_json"]
    if isinstance(locator, (str, bytes)):
        locator = json.loads(locator)
    expected_id = uuid.uuid5(uuid.NAMESPACE_URL, f"boyi:write-attempt:{row['lease_id']}:{row['request_id']}")
    return (
        isinstance(locator, dict)
        and row["receipt_id"] == str(expected_id)
        and row["target_ref_sha256"] == _json_hash(locator)
        and type(locator.get("schema")) is int and locator["schema"] == 1
        and locator.get("operation") == "storage.kv"
        and locator.get("action") == "put"
        and locator.get("automation_id") == row["automation_id"]
        and locator.get("content_sha256") == row["argument_sha256"]
        and locator.get("request_sha256") == hashlib.sha256(row["request_id"].encode()).hexdigest()
        and locator.get("role_sha256") == hashlib.sha256(SYSTEM_CAPABILITY_ROLE.encode()).hexdigest()
    )


def _category(row):
    if not row["linked"]:
        return "missing_invocation"
    if row["live"]:
        return "active"
    if row["external_attempt"]:
        return "unresolved_external"
    if row["receipt_id"] and _verified_locator(row):
        return "audit_internal_kv"
    # driver_worker identifies the request from the immutable job id. Only
    # the pre-spool configuration guard in driver_delivery.spool is eligible.
    if row["job_id"] and row["print_request"] == str(uuid.uuid5(uuid.NAMESPACE_URL, f"driver/print/{row['job_id']}")):
        return "audit_print_not_started"
    return "unresolved_evidence"


def release_history(pool, *, breakdown_plugins: frozenset[str] | None = None) -> dict:
    """Counts only. Missing rows, mismatches and other unknowns never become clearance."""
    with closing(pool()) as conn, conn.cursor() as cursor:
        cursor.execute(_EVIDENCE if breakdown_plugins is None else _INVENTORY)
        rows = cursor.fetchall()
        conn.rollback()
    observed, blockers = Counter(), Counter()
    groups = {}
    categories = Counter(dict.fromkeys((
        "active", "audit_internal_kv", "audit_print_not_started", "unresolved_external",
        "unresolved_evidence", "missing_invocation",
    ), 0))
    for row in rows:
        counts = {key: int(row[key]) for key in _COUNT_KEYS}
        category = _category(row)
        observed.update(counts)
        categories[category] += 1 if row["linked"] else sum(counts.values())
        if category not in ("audit_internal_kv", "audit_print_not_started"):
            blockers.update(counts)
            if breakdown_plugins is not None:
                key = _breakdown_key(row, category, breakdown_plugins)
                group = groups.setdefault(key, Counter())
                group.update(counts)
                group["unique_invocations"] += int(row["linked"])
                group["unlinked_rows"] += 0 if row["linked"] else sum(counts.values())
    report = {
        "unique_invocations": sum(int(row["linked"]) for row in rows),
        "unlinked_rows": categories["missing_invocation"],
        "categories": dict(categories),
        "observed": {key: observed[key] for key in _COUNT_KEYS},
        "blockers": {key: blockers[key] for key in _COUNT_KEYS if blockers[key]},
    }
    if breakdown_plugins is not None:
        report["breakdown"] = [
            dict(category=category, source=source, generation=generation, actions=list(actions), **totals)
            for (category, source, generation, actions), totals in sorted(groups.items())
        ]
        if any(sum(g[k] for g in groups.values()) != blockers[k] for k in _COUNT_KEYS):
            raise RuntimeError("release history blocker count mismatch")
    return report
