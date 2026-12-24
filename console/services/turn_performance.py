"""Read-only, aggregate view of recorded conversation turns (migration 084)."""

from __future__ import annotations

from typing import Callable

from shared.agent_action_audit import CHANNELS

WINDOWS = {"1": "近 1 小时", "24": "近 24 小时", "168": "近 7 天"}
CATEGORIES = ("fixed", "model", "unclassified", "all")

# Use the same DB clock as created_at. Rank the combined sample separately:
# the overall percentile cannot be reconstructed from each category's percentile.
_QUERY = """
WITH recorded AS (
    SELECT CASE WHEN outcome = 'FIXED' THEN 'fixed'
                WHEN NULLIF(TRIM(model), '') IS NOT NULL THEN 'model'
                ELSE 'unclassified' END AS category,
           duration_ms,
           CASE WHEN outcome = 'ERROR' OR NULLIF(TRIM(error_code), '') IS NOT NULL
                THEN 1 ELSE 0 END AS failed
      FROM agent_conversation_turns
     WHERE created_at >= TIMESTAMPADD(HOUR, -%s, NOW(6)) AND created_at < NOW(6)
       AND (%s = 'all' OR channel = %s)
), samples AS (
    SELECT category, duration_ms, failed FROM recorded
    UNION ALL
    SELECT 'all', duration_ms, failed FROM recorded
), ranked AS (
    SELECT category, duration_ms, failed,
           ROW_NUMBER() OVER (PARTITION BY category ORDER BY duration_ms) AS position_in_group,
           COUNT(*) OVER (PARTITION BY category) AS group_size
      FROM samples
)
SELECT /*+ MAX_EXECUTION_TIME(5000) */ category, COUNT(*) AS turns, SUM(failed) AS errors,
       MIN(CASE WHEN position_in_group * 100 >= group_size * 50 THEN duration_ms END) AS p50_ms,
       MIN(CASE WHEN position_in_group * 100 >= group_size * 95 THEN duration_ms END) AS p95_ms
  FROM ranked GROUP BY category
"""


class InvalidPerformanceFilter(ValueError):
    """The caller must choose a supported time window and channel."""


def read_performance(connect: Callable, *, channel: str, hours: str) -> dict:
    if channel not in CHANNELS | {"all"} or hours not in WINDOWS:
        raise InvalidPerformanceFilter("invalid performance filter")
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute(_QUERY, (int(hours), channel, channel))
        rows = cursor.fetchall()
    groups = {
        key: {"turns": 0, "errors": 0, "p50_ms": None, "p95_ms": None}
        for key in CATEGORIES
    }
    for row in rows:
        groups[row["category"]] = {field: int(row[field]) for field in groups[row["category"]]}
    total = groups["all"]["turns"]
    for field in ("turns", "errors"):
        if groups["all"][field] != sum(groups[key][field] for key in CATEGORIES if key != "all"):
            raise RuntimeError("inconsistent conversation totals")
    for group in groups.values():
        group["share_pct"] = round(group["turns"] * 100 / total, 1) if total else None
    return {"channel": channel, "hours": int(hours), "groups": groups, "cost": None}
