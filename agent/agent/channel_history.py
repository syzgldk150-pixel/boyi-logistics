"""Retire idle receiver incidents without touching deliveries, cursors or dedupe keys."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from agent.channel_inbox import GatewayUnavailable, _birth, _MAX_HEARTBEAT_AGE, _private

# An old v1 writer can set failed=1 again before recovery. Require the
# management-installed triggers that distinguish those same-value writes.
@lru_cache(maxsize=1)
def history_schema():
    path = Path(__file__).resolve().parents[1] / "migrations/sqlite/001_channel_history.sql"
    statements = path.read_text(encoding="utf-8").strip().removesuffix(";").split(";\n\n")
    names = ("channel_incidents", "one_open_incident", "channel_failure_mark", "channel_failure_interrupted")
    return dict(zip(names, statements, strict=True))


def installed(db):
    schema = history_schema()
    existing = dict(db.execute("SELECT name,sql FROM sqlite_master WHERE name IN (?,?,?,?)", tuple(schema)))
    if existing and existing != schema:
        raise GatewayUnavailable("Incompatible incident journal")
    return bool(existing)


def receipts_idle(directory, db):
    """No journal is normal only before the very first accepted message."""
    # A legacy poller can have extra receipts, never fewer than settled deliveries.
    # Keep the local comparison bounded, including inside the final short CAS.
    deadline = time.monotonic() + 0.05
    db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
    try:
        settled = db.execute("SELECT count(*) FROM deliveries WHERE phase='done'").fetchone()[0]
    finally:
        db.set_progress_handler(None, 0)
    path = directory.parent / "delivery.sqlite3"
    try:
        _private(path, directory=False)
    except FileNotFoundError:
        return not settled
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        return (not db.execute("SELECT 1 FROM receipts WHERE done=0 LIMIT 1").fetchone()
                and (not settled or db.execute("SELECT count(*) FROM receipts WHERE done=1").fetchone()[0] >= settled))


class FailureTracker:
    """An active reader supplies a freshly verified consumer lease for every sample."""

    def __init__(self, inbox):
        self.inbox = inbox
        self.reset()

    def reset(self):
        self.first = self.latest = self.started = None
        self.beats = 0

    def _sample(self, db, owner):
        if not installed(db):
            raise GatewayUnavailable("Incident journal unavailable")
        row = db.execute("""SELECT c.pid,c.born,c.stamp,i.id,i.marks,i.interruptions
            FROM channel c JOIN channel_incidents i ON i.archived_utc IS NULL
            WHERE c.singleton=1 AND c.protocol=1 AND c.app=? AND c.owner=?
              AND c.failed=1 AND c.busy=0 AND c.born=i.source_born AND c.owner=i.source_owner""",
                         (self.inbox._identity, owner)).fetchone()
        if row is None:
            return None
        pid, born, stamp, incident, marks, interruptions = row
        if (type(owner) is not int or owner <= 0 or type(pid) is not int or pid <= 0
                or type(stamp) is not float or not 0 <= time.monotonic() - stamp < _MAX_HEARTBEAT_AGE
                or _birth(pid) != born):
            return None
        if db.execute("SELECT 1 FROM deliveries WHERE phase IN ('waiting','claimed','unknown') LIMIT 1").fetchone():
            return None
        if self.inbox.channel == "wechat" and not receipts_idle(self.inbox.directory, db):
            return None
        return (incident, marks, interruptions, owner, pid, born), stamp

    def observe(self, owner):
        try:
            with self.inbox._db() as db:
                sample = self._sample(db, owner)
            if sample is None:
                self.reset()
                return False
            key, stamp = sample
            now = time.monotonic()
            if (not self.first or self.first[0] != key or stamp < self.latest
                    or stamp - self.latest >= _MAX_HEARTBEAT_AGE):
                self.first, self.started, self.beats = sample, now, 1
            elif stamp > self.latest:
                self.beats += 1
            self.latest = stamp
            if self.beats < 3 or stamp - self.first[1] < 2.0 or now - self.started < 2.0:
                return False
            self.reset()
            # Never wait for another heartbeat or query MySQL inside this lock.
            with self.inbox._db(write=True) as db:
                current = self._sample(db, owner)
                if current is None or current[0] != key or current[1] < stamp:
                    return False
                if db.execute("""UPDATE channel_incidents SET archived_utc=CURRENT_TIMESTAMP
                              WHERE id=? AND marks=? AND interruptions=? AND archived_utc IS NULL""",
                              key[:3]).rowcount != 1:
                    raise GatewayUnavailable("Incident changed")
                if db.execute("""UPDATE channel SET failed=0 WHERE singleton=1 AND failed=1
                              AND busy=0 AND owner=? AND pid=? AND born=?""", key[3:]).rowcount != 1:
                    raise GatewayUnavailable("Receiver changed")
            return True
        except Exception:
            self.reset()
            raise
