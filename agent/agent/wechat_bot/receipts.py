"""Crash-safe deduplication shared by the two local slots. No message bodies or tokens."""
from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import closing
from pathlib import Path


class UnconfirmedDelivery(RuntimeError):
    pass


class ReceiptJournal:
    def __init__(self, directory: Path):
        self.path = directory / "delivery.sqlite3"

    def claim(self, device_id: str, message_id: str) -> bytes | None:
        digest = hashlib.sha256(f"{device_id}:{message_id}".encode()).digest()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        with closing(sqlite3.connect(self.path, timeout=1)) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS receipts (
                digest BLOB PRIMARY KEY, done INTEGER NOT NULL CHECK (done IN (0,1)))""")
            conn.execute("CREATE INDEX IF NOT EXISTS receipts_pending ON receipts(done) WHERE done=0")
            if conn.execute("INSERT OR IGNORE INTO receipts VALUES (?,0)", (digest,)).rowcount == 1:
                return digest
            if conn.execute("SELECT done FROM receipts WHERE digest=?", (digest,)).fetchone() == (1,):
                return None
            # The prior process may already have invoked a non-idempotent operation.
            raise UnconfirmedDelivery("WeChat delivery outcome unknown")

    def confirm(self, digest: bytes):
        with closing(sqlite3.connect(self.path, timeout=1)) as conn, conn:
            updated = conn.execute("UPDATE receipts SET done=1 WHERE digest=? AND done=0", (digest,))
            if updated.rowcount != 1:
                raise UnconfirmedDelivery("WeChat delivery receipt missing")

    def outstanding(self) -> int:
        try:
            self.path.stat()
        except FileNotFoundError:
            return 0
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as conn:
            return conn.execute("SELECT COUNT(*) FROM receipts WHERE done=0").fetchone()[0]
