"""Private, single-host channel inbox shared by the gateway and the two Agent slots.

The SDK callback may return only after a commit. A claim survives an Agent crash,
so another owner never replays an event whose business result may already exist.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
import hmac
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from Crypto.Cipher import AES

_PROTOCOL = 1
_MAX_WIRE_BYTES = 512 * 1024
_MAX_HEARTBEAT_AGE = 4.0


class GatewayUnavailable(RuntimeError):
    """No valid evidence allowing ingress, delivery or handover."""


def _birth(pid: int) -> str:
    # PID reuse, plus a reboot with the same CLOCK_MONOTONIC value, must not
    # turn a stale heartbeat into a live issuer.
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    ticks = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    return f"{boot}:{ticks}"


def _private(path: Path, *, directory: bool) -> None:
    s = path.lstat()
    valid = stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink == 1
    if not valid or s.st_uid != os.geteuid() or s.st_mode & 0o077:
        raise GatewayUnavailable("Unsafe gateway state")


@dataclass(frozen=True)
class Snapshot:
    owner: int
    waiting: int
    unfinished: int
    failed: bool = False


class Inbox:
    def __init__(self, directory: Path, app: str, secret: str, *, channel: str, kinds: tuple[str, ...]):
        if not app or not secret:
            raise GatewayUnavailable("Missing channel configuration")
        self.kinds = kinds
        self.channel = channel
        self.directory = directory
        self.path = directory / "inbox.sqlite3"
        # Domain separation keeps message storage independent of API signing.
        root = hmac.digest(secret.encode(), f"boyi.{channel}.gateway.v1\0".encode() + app.encode(), "sha256")
        self._enc = hmac.digest(root, b"payload", "sha256")
        self._mac = hmac.digest(root, b"identity", "sha256")
        self._identity = hmac.digest(root, b"application", "sha256")

    @contextmanager
    def _db(self, *, write=False):
        _private(self.directory, directory=True)
        _private(self.path, directory=False)
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=" + mode, uri=True, timeout=1)) as db:
            if write:
                db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    def initialize(self):
        """Only the exclusive gateway initializes files. Slots never create them."""
        try:
            self.directory.mkdir(mode=0o700)
            fresh = True
        except FileExistsError:
            fresh = False
        _private(self.directory, directory=True)
        if fresh:
            os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        with self._db(write=True) as db:
            if not fresh:
                # A missing/truncated existing inbox may have lost dedupe
                # receipts. Never turn its loss into an empty, healthy inbox.
                if db.execute("SELECT protocol,app FROM channel").fetchall() != [(_PROTOCOL, self._identity)]:
                    raise GatewayUnavailable("Existing inbox identity mismatch")
                db.execute("SELECT event,fingerprint,body,phase FROM deliveries LIMIT 0")
                if self.channel == "feishu":
                    # A restart loses the SDK's in-memory fragment buffer.
                    db.execute("UPDATE channel SET failed=1 WHERE busy=1")
                db.execute("UPDATE channel SET owner=NULL,stamp=NULL")
                return
            db.execute("""CREATE TABLE IF NOT EXISTS channel(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), protocol INTEGER NOT NULL,
                app BLOB NOT NULL, owner INTEGER, pid INTEGER, born TEXT, stamp REAL,
                failed INTEGER NOT NULL DEFAULT 0, busy INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS deliveries(
                event BLOB PRIMARY KEY, fingerprint BLOB NOT NULL, body BLOB,
                phase TEXT NOT NULL CHECK(phase IN ('waiting','claimed','done','unknown')))""")
            db.execute("CREATE INDEX IF NOT EXISTS delivery_phase ON deliveries(phase)")
            db.execute("INSERT INTO channel(singleton,protocol,app) VALUES (1,?,?)",
                       (_PROTOCOL, self._identity))

    def heartbeat(self, owner: int | None, *, busy: bool = False):
        pid = os.getpid()
        with self._db(write=True) as db:
            row = db.execute("UPDATE channel SET owner=?,pid=?,born=?,stamp=?,busy=? WHERE protocol=? AND app=?",
                             (owner, pid, _birth(pid), time.monotonic(), int(busy), _PROTOCOL, self._identity))
            if row.rowcount != 1:
                raise GatewayUnavailable("Missing gateway identity")

    def record_busy(self, busy: bool):
        # Synchronous with ingress. This does not renew the liveness proof.
        with self._db(write=True) as db:
            if db.execute("UPDATE channel SET busy=? WHERE protocol=? AND app=?",
                          (int(busy), _PROTOCOL, self._identity)).rowcount != 1:
                raise GatewayUnavailable("Missing gateway identity")

    def record_failure(self):
        # Count repeated marks even before the active reader can observe them.
        with self._db(write=True) as db:
            db.execute("UPDATE channel SET failed=1")

    def snapshot(self) -> Snapshot:
        with self._db() as db:
            row = db.execute("SELECT owner,pid,born,stamp,failed,busy FROM channel WHERE protocol=? AND app=?",
                             (_PROTOCOL, self._identity)).fetchone()
            if row is None:
                raise GatewayUnavailable("Incompatible channel gateway")
            owner, pid, born, stamp, failed, busy = row
            if failed not in (0, 1) or busy not in (0, 1):
                raise GatewayUnavailable("Invalid channel flags")
            if (type(owner) is not int or owner <= 0 or type(pid) is not int or pid <= 0
                    or not isinstance(stamp, float) or not 0 <= time.monotonic() - stamp < _MAX_HEARTBEAT_AGE
                    or _birth(pid) != born):
                raise GatewayUnavailable("Disconnected or stale channel gateway")
            counts = dict(db.execute("SELECT phase,count(*) FROM deliveries "
                                     "WHERE phase IN ('waiting','claimed','unknown') GROUP BY phase"))
            return Snapshot(owner, counts.get("waiting", 0),
                            failed + busy + counts.get("claimed", 0) + counts.get("unknown", 0), bool(failed))

    def observe_owner(self, cursor, lock_name: str):
        state = self.snapshot()
        cursor.execute("SELECT IS_USED_LOCK(%s) AS gateway_owner", (lock_name,))
        owner = (cursor.fetchone() or {}).get("gateway_owner")
        if type(owner) is not int or owner != state.owner:
            raise GatewayUnavailable("Channel ownership mismatch")
        return state

    def receive(self, kind: str, fields: dict):
        event_id = fields.get("event_id")
        if kind not in self.kinds or not isinstance(event_id, str) or not event_id.strip():
            raise GatewayUnavailable("Unsupported event or missing event identity")
        data = json.dumps([kind, fields], sort_keys=True, separators=(",", ":")).encode()
        if len(data) > _MAX_WIRE_BYTES:
            raise GatewayUnavailable("Oversized channel event")
        key = hmac.digest(self._mac, b"event:" + event_id.encode(), "sha256")
        fingerprint = hmac.digest(self._mac, b"body:" + data, "sha256")
        cipher = AES.new(self._enc, AES.MODE_GCM, nonce=os.urandom(12))
        cipher.update(key)
        encrypted, tag = cipher.encrypt_and_digest(data)
        with self._db(write=True) as db:
            previous = db.execute("SELECT fingerprint FROM deliveries WHERE event=?", (key,)).fetchone()
            if previous is not None:
                if not hmac.compare_digest(previous[0], fingerprint):
                    raise GatewayUnavailable("Conflicting duplicate event")
                return key
            db.execute("INSERT INTO deliveries VALUES (?,?,?,'waiting')",
                       (key, fingerprint, cipher.nonce + tag + encrypted))
        return key

    def phase(self, key: bytes):
        with self._db() as db:
            row = db.execute("SELECT phase FROM deliveries WHERE event=?", (key,)).fetchone()
            if row is None:
                raise GatewayUnavailable("Missing channel receipt")
            return row[0]

    def claim(self):
        with self._db(write=True) as db:
            row = db.execute("SELECT event,body FROM deliveries WHERE phase='waiting' ORDER BY rowid LIMIT 1").fetchone()
            if row is None:
                return None
            key, encrypted = row
            cipher = AES.new(self._enc, AES.MODE_GCM, nonce=encrypted[:12])
            cipher.update(key)
            kind, fields = json.loads(cipher.decrypt_and_verify(encrypted[28:], encrypted[12:28]))
            if db.execute("UPDATE deliveries SET phase='claimed' WHERE event=? AND phase='waiting'",
                          (key,)).rowcount != 1:
                raise GatewayUnavailable("channel event claim failed")
            return key, kind, fields

    def settle(self, key: bytes, *, confirmed: bool):
        with self._db(write=True) as db:
            result = db.execute("UPDATE deliveries SET phase=?,body=CASE WHEN ? THEN NULL ELSE body END "
                                "WHERE event=? AND phase='claimed'",
                                ("done" if confirmed else "unknown", confirmed, key))
            if result.rowcount != 1:
                raise GatewayUnavailable("Missing channel claim")
