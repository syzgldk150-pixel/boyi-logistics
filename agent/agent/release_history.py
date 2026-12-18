"""Check only live Direct work, independently of historical business outcomes."""
from __future__ import annotations

from contextlib import closing


# A finished request can still have a live lease or an outstanding write. Each
# resource owns its own lifetime. Never infer closure from its parent, or join
# historical results to a project, channel, version, or receipt for clearance.
_DOMAINS = {
    "invocation_rows": (
        "automation_plugin_invocations", "status", "finished_at",
        ("STARTING", "RUNNING", "CANCELLING"),
        ("COMPLETED", "FAILED", "CANCELLED", "WRITE_OUTCOME_UNKNOWN"),
    ),
    "execution_leases": (
        "automation_project_generation_leases", "outcome", "released_at",
        ("RUNNING", "VERIFYING"),
        ("SUCCEEDED", "FAILED_BEFORE_WRITE", "WRITE_VERIFIED", "WRITE_OUTCOME_UNKNOWN"),
    ),
    "external_writes": (
        "automation_write_attempt_receipts", "outcome", None,
        ("STARTED",),
        ("WRITE_VERIFIED", "NOT_APPLIED", "WRITE_OUTCOME_UNKNOWN"),
    ),
}


def _counts(domain, table, field, end, active, terminal):
    # All identifiers and states are fixed literals above. Each table returns
    # one row even when empty, so a missing response cannot be read as zero.
    states = ", ".join(f"'{name}'" for name in terminal)
    live = ", ".join(f"'{name}'" for name in active)
    tests = {
        name: f"BINARY {field}='{name}'" if name in active else "FALSE"
        for name in _BUCKETS
    }
    tests["MISSING_END"] = f"{end} IS NULL AND BINARY {field} IN ({states})" if end else "FALSE"
    tests["UNRECOGNIZED"] = f"{field} IS NULL OR BINARY {field} NOT IN ({live}, {states})"
    columns = ", ".join(f"COUNT(CASE WHEN {expr} THEN 1 END) AS `{key}`" for key, expr in tests.items())
    where = f"{field} IS NULL OR BINARY {field} NOT IN ({states})"
    if end:
        where += f" OR {end} IS NULL"
    return f"SELECT /*+ MAX_EXECUTION_TIME(3000) */ '{domain}' AS domain, {columns} FROM {table} WHERE {where}"


_BUCKETS = ("STARTING", "RUNNING", "CANCELLING", "VERIFYING", "STARTED", "MISSING_END", "UNRECOGNIZED")
_QUERY = " UNION ALL ".join(_counts(domain, *spec) for domain, spec in _DOMAINS.items())


def release_history(pool, *, breakdown=False) -> dict:
    """One statement snapshot. A fresh query observes terminal transitions immediately."""
    with closing(pool()) as conn, conn.cursor() as cursor:
        cursor.execute(_QUERY)
        rows = cursor.fetchall()
        conn.rollback()
    blockers, details, seen = {}, [], set()
    for row in rows:
        if (not isinstance(row, dict) or row.keys() != {"domain", *_BUCKETS}
                or row["domain"] not in _DOMAINS or row["domain"] in seen
                or any(type(row[k]) is not int or row[k] < 0 for k in _BUCKETS)):
            raise RuntimeError("invalid release activity snapshot")
        domain = row["domain"]
        seen.add(domain)
        for state in _BUCKETS:
            count = row[state]
            if count:
                blockers[domain] = blockers.get(domain, 0) + count
                if breakdown:
                    details.append({"domain": domain, "state": state, "count": count})
    if seen != _DOMAINS.keys():
        raise RuntimeError("incomplete release activity snapshot")
    report = {"blockers": blockers}
    if breakdown:
        report["breakdown"] = details
    return report


def release_generation_ready(generations) -> bool:
    """Keep runtime readiness independent of historical write-result warnings.

    The normal generation health and plugin upgrade protections are unchanged.
    A historical warning is never evidence that an active lease was released.
    """
    if not isinstance(generations, dict) or generations.get("active_lease_count", 0) != 0:
        return False
    projects = generations.get("blocked_projects", {})
    if not isinstance(projects, dict):
        return False
    if generations.get("healthy") is True:
        return not projects
    return (
        generations.get("healthy") is False and bool(projects)
        and type(generations.get("active_lease_count")) is int
        and type(generations.get("project_count")) is int
        and generations["project_count"] >= len(projects)
        and generations["project_count"] == generations.get("committed_count")
        and all(reasons == ["WRITE_OUTCOME_UNKNOWN"] for reasons in projects.values())
    )
