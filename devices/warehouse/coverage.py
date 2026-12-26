"""Read the existing recorder's coverage and motion intervals, never its AI jobs or configuration."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from .events import LOCAL, read_only, stamp


def _local(value: str) -> datetime:
    return datetime.fromisoformat(stamp(value)).replace(tzinfo=None, microsecond=0)


def _tag(value: datetime) -> str:
    return stamp(value.replace(tzinfo=LOCAL))


def coverage(index: str | Path, since: str, until: str) -> dict:
    start, stop = _local(since), _local(until)
    if stop <= start or stop - start > timedelta(days=1):
        raise ValueError("活动索引按大于零且不超过一天的时间窗查询")
    if Path(index).suffix.lower() not in {".sqlite", ".sqlite3", ".db"}:
        raise ValueError("请选择本地录像活动索引")
    result = []
    with read_only(index) as db:
        db.execute("BEGIN")
        for camera in range(1, 8):
            cursor, gaps, motion, count = start, [], [], 0
            rows = db.execute(
                """
                SELECT kind,start,end,area FROM periods
                WHERE kind IN ('coverage','motion') AND channel=? AND end>=? AND start<=?
                ORDER BY start,end
            """,
                (camera, str(start), str(stop)),
            )
            for kind, begin, end, area in rows:
                left, right = max(start, datetime.fromisoformat(begin)), min(stop, datetime.fromisoformat(end))
                if left > right:
                    raise ValueError("录像活动索引时段不合法")
                if kind == "coverage":
                    if (left - cursor).total_seconds() > 6:
                        gaps.append([_tag(cursor), _tag(left)])
                    cursor = max(cursor, right)
                    count += 1
                else:
                    motion.append({"from": _tag(left), "to": _tag(right), "area": area})
            if not count or (stop - cursor).total_seconds() > 6:
                gaps.append([_tag(cursor), _tag(stop)])
            result.append(
                {
                    "camera": camera,
                    "coverage_segments": count,
                    "gaps": gaps,
                    "motion": motion,
                    "motion_count": len(motion),
                }
            )
    return {"from": _tag(start), "to": _tag(stop), "cameras": result}
