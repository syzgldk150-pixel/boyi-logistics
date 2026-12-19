"""Read only aggregate WeChat handover evidence. Never approve a release or mutate a receipt."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import stat
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone

ROOT = Path("/home/boyce/agent/agent/state/wechat_bot")


def _private(path: Path, *, directory=False) -> None:
    meta = path.lstat()
    kind = stat.S_ISDIR(meta.st_mode) if directory else stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1
    if (not kind or meta.st_uid != os.geteuid() or meta.st_mode & 0o077
            or path.resolve(strict=True) != path):
        raise ValueError("unsafe state path")


@contextmanager
def _read(path: Path):
    _private(path)
    # The gateway uses SQLite rollback journals. Do not create a WAL shared-memory
    # file or try to recover an interrupted transaction as part of diagnostics.
    if any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("active journal")
    with path.open("rb") as stream:
        header = stream.read(20)
    if header[:16] != b"SQLite format 3\x00" or header[18:20] != b"\x01\x01":
        raise ValueError("unexpected SQLite format")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        deadline = time.monotonic() + 2
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        db.execute("BEGIN")
        yield db


def diagnose(root: Path) -> dict:
    _private(root, directory=True)
    _private(root / "gateway", directory=True)
    with _read(root / "gateway/inbox.sqlite3") as db:
        rows = db.execute("SELECT singleton,protocol,failed,busy FROM channel LIMIT 2").fetchall()
        if len(rows) != 1 or rows[0][:2] != (1, 1) or any(bit not in (0, 1) for bit in rows[0][2:]):
            raise ValueError("unknown gateway state")
        failed, busy = rows[0][2:]
        phases = dict.fromkeys(("waiting", "claimed", "unknown"), 0)
        phases.update(db.execute("SELECT phase,count(*) FROM deliveries "
                                 "WHERE phase IN ('waiting','claimed','unknown') GROUP BY phase"))
    # Independent transaction; there is no common snapshot across the two files.
    journal = root / "delivery.sqlite3"
    pending = None
    try:
        journal.lstat()
    except FileNotFoundError:
        pass  # A gateway may never have claimed its first message. Do not create a file.
    else:
        with _read(journal) as db:
            pending = db.execute("SELECT count(*) FROM receipts WHERE done=0").fetchone()[0]
    return {"observed_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "failed_flag": failed, "busy_flag": busy, **phases,
            "wechat_inbox_unverified": failed + busy + phases["claimed"] + phases["unknown"],
            "receipt_journal_present": pending is not None, "outstanding_receipts": pending}


def main() -> int:
    try:
        report = diagnose(ROOT)
    except (OSError, ValueError, sqlite3.Error, RuntimeError):
        print(json.dumps({"diagnosis": "unavailable"}))
        return 2
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["wechat_inbox_unverified"] or report["waiting"]
                    or report["outstanding_receipts"] != 0))


if __name__ == "__main__":
    raise SystemExit(main())
