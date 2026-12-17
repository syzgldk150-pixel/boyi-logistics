"""Short-lived, host-local original-page grants shared by both Console slots."""

import hashlib
import hmac
import json
import os
from pathlib import Path
import time


class GrantStore:
    """Only keyed lookup, one-time consumption and expiry are supported.

    Never store a bearer token or a MySQL session ID on disk. The live MySQL
    session remains authoritative for expiry, identity and permissions.
    """

    def __init__(self, directory: Path, scope: str, secret: bytes):
        self.directory = directory
        self.scope = scope
        self.key = hmac.digest(secret, f"original-page-v1:{scope}".encode(), "sha256")
        self._next_cleanup = 0.0

    def _path(self, token: str) -> Path:
        name = hmac.digest(self.key, token.encode(), "sha256").hex()
        return self.directory / f"{self.scope}-{name}"

    def _signature(self, path: Path, body: bytes) -> bytes:
        return hmac.digest(self.key, path.name.encode() + b"\0" + body, "sha256")

    def __setitem__(self, token: str, state: dict) -> None:
        path = self._path(token)
        digest = hashlib.sha256(state["session_id"].encode()).hexdigest()
        body = json.dumps({
            "provider": state["provider"],
            "session_digest": digest,
            "expires_at": state["expires_at"],
        }, separators=(",", ":")).encode()
        # The bearer is sent only after close. An exclusive create also prevents
        # accidentally replacing another slot's grant.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(self._signature(path, body) + body)

    def _read(self, path: Path) -> dict | None:
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return None
        tag, body = raw[:32], raw[32:]
        if not hmac.compare_digest(tag, self._signature(path, body)):
            return None
        return json.loads(body)

    def get(self, token: str) -> dict | None:
        return self._read(self._path(token)) if token else None

    def pop(self, token: str, default=None):
        state = self.get(token)
        if not state:
            return default
        # Two readers can see the same grant, but only one unlink succeeds.
        try:
            self._path(token).unlink()
        except FileNotFoundError:
            return default
        return state

    def prune(self, now: float) -> None:
        if now < self._next_cleanup:
            return
        self._next_cleanup = now + 60
        for path in self.directory.glob(f"{self.scope}-*"):
            state = self._read(path)
            if state and state["expires_at"] <= now:
                path.unlink(missing_ok=True)
            elif not state:
                # Avoid deleting a grant still being created by another slot.
                try:
                    if path.stat().st_mtime < time.time() - 3600:
                        path.unlink(missing_ok=True)
                except FileNotFoundError:
                    pass
