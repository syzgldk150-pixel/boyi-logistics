"""Append-only evidence journal and strictly bounded metadata for the MCP host."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

from shared.warehouse_contract import (
    CODE as CODE,
)
from shared.warehouse_contract import (
    FIELDS as FIELDS,
)
from shared.warehouse_contract import (
    IDENTIFIER as IDENTIFIER,
)
from shared.warehouse_contract import (
    KINDS as KINDS,
)
from shared.warehouse_contract import (
    LINKS as LINKS,
)
from shared.warehouse_contract import (
    LOCAL as LOCAL,
)
from shared.warehouse_contract import (
    check_id as check_id,
)
from shared.warehouse_contract import (
    encode as encode,
)
from shared.warehouse_contract import (
    reference as reference,
)
from shared.warehouse_contract import (
    stamp as stamp,
)
from shared.warehouse_contract import (
    validate as validate,
)

_DATABASE_ID = 0x42595731  # BYW1. Never initialize or mutate another application's database.
_VERSION = 1


def _check_database(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA application_id").fetchone()[0] != _DATABASE_ID:
        raise ValueError("该数据库不是仓库事件库")
    if db.execute("PRAGMA user_version").fetchone()[0] != _VERSION:
        raise ValueError("不支持的事件库版本")


@contextmanager
def journal(path: Path | str) -> Iterator[sqlite3.Connection]:
    """Explicitly create our own local file only. The existing recorder index is read-only."""
    path = Path(path).expanduser()
    if path.is_symlink():
        raise ValueError("事件库不能是符号链接")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = False
    try:
        fd = os.open(path, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600)
    except FileExistsError:
        if not path.is_file() or path.stat().st_mode & 0o077:
            raise ValueError("事件库必须为私有普通文件，请核对文件权限")
    else:
        os.close(fd)
        fresh = True
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if fresh:
            db.executescript(f"""
                BEGIN IMMEDIATE;
                PRAGMA application_id={_DATABASE_ID};
                PRAGMA user_version={_VERSION};
                CREATE TABLE events (
                  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
                  code TEXT, at TEXT NOT NULL, wire TEXT NOT NULL, local TEXT NOT NULL
                );
                CREATE INDEX events_time ON events(at,seq);
                CREATE INDEX events_code ON events(code,seq);
                CREATE TABLE samples (ref TEXT PRIMARY KEY, at TEXT NOT NULL, jpeg BLOB NOT NULL);
                CREATE INDEX samples_time ON samples(at);
                CREATE TABLE checkpoints (name TEXT PRIMARY KEY, state TEXT NOT NULL);
                COMMIT;
            """)
        _check_database(db)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        yield db


@contextmanager
def read_only(path: Path | str) -> Iterator[sqlite3.Connection]:
    uri = Path(path).expanduser().resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        yield db


def get_checkpoint(db: sqlite3.Connection, name: str) -> dict | None:
    row = db.execute("SELECT state FROM checkpoints WHERE name=?", (name,)).fetchone()
    return json.loads(row[0]) if row else None


def checkpoint(db: sqlite3.Connection, name: str, state: dict) -> None:
    db.execute(
        "INSERT INTO checkpoints VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET state=excluded.state",
        (name, encode(state)),
    )


def append(db: sqlite3.Connection, event: dict, *, local: dict | None = None, jpeg: bytes | None = None) -> bool:
    """Caller groups evidence and source checkpoint in a single transaction."""
    event = validate(event)
    raw = encode(event)
    existing = db.execute("SELECT wire FROM events WHERE id=?", (event["event_id"],)).fetchone()
    if existing:
        if existing[0] != raw:
            raise ValueError("同一事件编号对应不同内容")
        return False
    if jpeg is not None:
        if "evidence_ref" not in event or not 0 < len(jpeg) <= 1_000_000:
            raise ValueError("本地证据图缺少引用或过大")
        db.execute("INSERT OR IGNORE INTO samples VALUES(?,?,?)", (event["evidence_ref"], event["observed_at"], jpeg))
    db.execute(
        "INSERT INTO events(id,code,at,wire,local) VALUES (?,?,?,?,?)",
        (event["event_id"], event["code"], event["observed_at"], raw, encode(local or {})),
    )
    return True


def trim_thumbnails(db: sqlite3.Connection, keep: int) -> None:
    """Remove only this component's bounded preview cache. The evidence journal and NVR remain untouched."""
    if type(keep) is not int or keep < 1:
        raise ValueError("缓存数量必须为正整数")
    db.execute(
        "DELETE FROM samples WHERE rowid IN (SELECT rowid FROM samples ORDER BY at DESC,rowid DESC LIMIT -1 OFFSET ?)",
        (keep,),
    )


def query_events(
    database: str | Path,
    *,
    code: str | None = None,
    since: str | None = None,
    until: str | None = None,
    after: int = 0,
    limit: int = 100,
) -> dict:
    """Keyset pagination by ingestion sequence includes late observations and operator reviews."""
    if type(after) is not int or not 0 <= after < 2**63 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("查询游标或每批数量无效")
    filters, args = ["seq>?"], [after]
    if code is not None:
        if not isinstance(code, str) or not CODE.fullmatch(code):
            raise ValueError("条码格式无效")
        filters.append("code=?")
        args.append(code)
    if since is not None and until is not None and stamp(since) > stamp(until):
        raise ValueError("结束时间早于开始时间")
    for op, value in ((">=", since), ("<=", until)):
        if value is not None:
            filters.append("at" + op + "?")
            args.append(stamp(value))
    with read_only(database) as db:
        _check_database(db)
        rows = db.execute(
            "SELECT seq,wire FROM events WHERE " + " AND ".join(filters) + " ORDER BY seq LIMIT ?", [*args, limit + 1]
        ).fetchall()
    page = rows[:limit]
    return {
        "schema_version": 1,
        "events": [validate(json.loads(row[1])) for row in page],
        "next_cursor": page[-1][0] if page else after,
        "has_more": len(rows) > limit,
    }


def confirm(
    db: sqlite3.Connection,
    source: str,
    *,
    code: str,
    pallet_id: str | None = None,
    kind: str | None = None,
    verified: bool = False,
) -> str:
    """A review confirms this observation only. Never extrapolate through an occlusion."""
    if verified is not True:
        raise ValueError("必须先查看原始画面并明确确认目标")
    row = db.execute("SELECT wire,local FROM events WHERE id=?", (check_id(source),)).fetchone()
    if not row:
        raise ValueError("找不到指定的待核画面")
    original = validate(json.loads(row[0]))
    if original["kind"] == "gap" or original["association"] != "candidate" or not original.get("evidence_ref"):
        raise ValueError("只能核对有画面引用的原始候选事件")
    if kind == "gap":
        raise ValueError("不可确认缺失时段")
    reviewed = dict(
        original,
        association="pallet" if pallet_id else "piece",
        code=code,
        pallet_id=pallet_id,
        kind=kind or original["kind"],
    )
    reviewed["event_id"] = reference("review", source, code, pallet_id, reviewed["kind"])
    if not CODE.fullmatch(code):
        raise ValueError("条码格式不正确")
    for prior_id, local in db.execute(
        "SELECT id,local FROM events WHERE code=? AND at=?", (code, reviewed["observed_at"])
    ):
        if json.loads(local).get("reviewed_from") == source and prior_id != reviewed["event_id"]:
            raise ValueError("同一帧的同一条码已核对，请先复查已有记录")
    append(db, reviewed, local={**json.loads(row[1]), "reviewed_from": source})
    return reviewed["event_id"]
