"""Process-local admission and same-UID release control for managed service slots.

The listener is a Unix socket in an owner-only directory. There is no public
control route. Boot identity and revision prevent stale or replayed transitions.
"""
from __future__ import annotations

import json
import os
import re
import socket
import socketserver
import stat
import struct
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


class ReleaseBlocked(RuntimeError):
    """A safe, non-sensitive release failure code."""


def private_directory(path: Path) -> None:
    if not path.is_absolute() or path.resolve() != path:
        raise ReleaseBlocked("unsafe_control_path")
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ReleaseBlocked("unsafe_control_directory")


@dataclass(frozen=True)
class SlotIdentity:
    service: str
    slot: str
    sha: str
    role: str
    root: Path
    epoch: int

    def __post_init__(self):
        if (self.service not in ("agent", "console") or self.slot not in ("A", "B")
                or self.role not in ("active", "candidate") or self.epoch <= 0
                or not re.fullmatch("[0-9a-f]{40}", self.sha)):
            raise ReleaseBlocked("invalid_slot_identity")

    @classmethod
    def from_env(cls, service: str) -> SlotIdentity | None:
        fields = ("SLOT", "SHA", "ROLE", "CONTROL_DIR", "EPOCH")
        values = [os.environ.get("BOYI_RELEASE_" + key) for key in fields]
        if all(x is None for x in values):
            return None
        if not all(values):
            raise ReleaseBlocked("incomplete_slot_identity")
        slot, sha, role, root, epoch = values
        return cls(service, slot, sha, role, Path(root), int(epoch))

    @property
    def address(self) -> Path:
        return self.root / f"{self.service}-{self.slot}.sock"

    def target(self) -> dict:
        return {"service": self.service, "slot": self.slot, "sha": self.sha, "epoch": self.epoch}


def _peer(sock):
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    pid, uid, _ = struct.unpack("3i", raw)
    if uid != os.geteuid():
        raise ReleaseBlocked("wrong_control_peer")
    return pid


def _receive(reader):
    packet = reader.readline(16385)
    if len(packet) > 16384 or not packet.endswith(b"\n"):
        raise ReleaseBlocked("control_frame")
    result = json.loads(packet)
    if not isinstance(result, dict):
        raise ReleaseBlocked("control_shape")
    return result


def _wire(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode() + b"\n"


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            _peer(self.connection)
            self.connection.settimeout(5)
            response = self.server.manager.command(_receive(self.rfile))
        except Exception as exc:
            response = {"error": str(exc) if isinstance(exc, ReleaseBlocked) else "control_failed"}
        try:
            self.wfile.write(_wire(response))
        except OSError:
            pass  # Caller must query the slot after any lost acknowledgement.


class _Server(socketserver.UnixStreamServer):
    def handle_error(self, request, client_address):
        pass  # Never put request content on stderr.


class SlotControl:
    def __init__(self, identity: SlotIdentity, *, blockers: Callable[[], dict[str, int]],
                 transition: Callable[[str], None], evidence: Callable[[], dict] | None = None):
        self.identity = identity
        self._blockers, self._transition = blockers, transition
        self._evidence = evidence
        self._condition = threading.Condition()
        self._command_lock = threading.Lock()
        self._accepting = identity.role == "active"
        self._stopped = False
        self._active = self._waiting = 0
        self._state = "active" if self._accepting else "standby"
        self._boot = uuid.uuid4().hex
        self._revision = 0
        self._server = None

    @property
    def accepting(self):
        with self._condition:
            return self._accepting

    def enter(self, timeout: float = 5.0) -> bool:
        with self._condition:
            if not self._accepting and not self._stopped:
                if not timeout or self._waiting >= 128:
                    return False
                self._waiting += 1
                try:
                    self._condition.wait_for(lambda: self._accepting or self._stopped, timeout=timeout)
                finally:
                    self._waiting -= 1
            if not self._accepting or self._stopped:
                return False
            self._active += 1
            return True

    def try_enter(self):
        return self.enter(0)

    def leave(self):
        with self._condition:
            if self._active < 1:
                raise RuntimeError("unbalanced slot admission")
            self._active -= 1
            self._condition.notify_all()

    def _gate(self, opened):
        with self._condition:
            if self._stopped:
                raise ReleaseBlocked("slot_stopped")
            self._accepting = opened
            self._condition.notify_all()

    def _counts(self):
        try:
            counts = self._blockers()
            if not isinstance(counts, dict) or any(
                    not isinstance(key, str) or not re.fullmatch("[a-z][a-z0-9_]{0,63}", key)
                    or type(count) is not int or count < 0 for key, count in counts.items()):
                raise ValueError
            counts = {key: n for key, n in counts.items() if n}
        except Exception:
            counts = {"status_unavailable": 1}
        with self._condition:
            if self._active:
                counts["admitted_requests"] = self._active
        return counts

    def _status(self):
        proof = self._evidence() if self._evidence else {}
        if not isinstance(proof, dict) or any(
                key not in {"owner_id", "session_id", "owns_lock", "business_started", "wechat_ready", "channel_modes"}
                or (key == "channel_modes" and (type(value) is not int or not 0 <= value <= 3))
                or (value is not None and type(value) not in (bool, int))
                for key, value in proof.items()):
            raise ReleaseBlocked("invalid_evidence")
        return dict(self.identity.target(), evidence=proof, boot=self._boot, revision=self._revision,
                    state=self._state, pid=os.getpid(), waiting=self._waiting,
                    blockers=self._counts(), accepting=self.accepting)

    def command(self, req):
        with self._command_lock:
            action = req.get("action")
            if any(req.get(k) != v for k, v in self.identity.target().items()):
                raise ReleaseBlocked("wrong_slot")
            if action == "status":
                return self._status()
            if req.get("boot") != self._boot or req.get("revision") != self._revision:
                raise ReleaseBlocked("stale_operation")
            steps = {"freeze": ("active", "frozen"), "thaw": ("frozen", "active"),
                     "release": ("frozen", "released"), "reacquire": ("released", "frozen"),
                     "promote": ("standby", "prepared"), "activate": ("prepared", "active")}
            if action not in steps or steps[action][0] != self._state:
                raise ReleaseBlocked("invalid_transition")
            if action in ("release", "reacquire") and self.identity.service != "agent":
                raise ReleaseBlocked("invalid_service")
            if action in ("freeze", "release", "promote") and self._counts():
                raise ReleaseBlocked("slot_busy")
            if action == "freeze":
                self._gate(False)
                with self._condition:
                    if self._active:
                        self._gate(True)
                        raise ReleaseBlocked("late_admission")
            self._revision += 1
            # An interrupted callback can already have changed the lease. Do
            # not advertise the prior state or retry an ambiguous operation.
            self._state = "uncertain"
            try:
                self._transition(action)
            except Exception:
                if action == "freeze":
                    self._transition("thaw")
                    self._state = "active"
                    self._gate(True)
                elif action == "release" and self._evidence:
                    # A late business check or schedule export can fail while
                    # the incumbent still holds the MySQL session. Its lease,
                    # never the transport error, determines the next step.
                    proof = self._status()["evidence"]
                    if (proof.get("owns_lock") is True and type(proof.get("session_id")) is int
                            and proof.get("owner_id") == proof["session_id"]
                            and proof.get("business_started") is True):
                        self._state = "frozen"
                    elif (proof.get("owns_lock") is False and proof.get("business_started") is False
                          and proof["owner_id"] is None and proof["session_id"] is None):
                        self._state = "released"
                raise ReleaseBlocked("transition_failed") from None
            self._state = steps[action][1]
            if self._state == "active":
                self._gate(True)
            return self._status()

    def start(self):
        path = self.identity.address
        private_directory(path.parent)
        if path.exists() or path.is_symlink():
            raise ReleaseBlocked("occupied_control_path")
        server = _Server(str(path), _Handler)
        server.manager = self
        path.chmod(0o600)
        self._inode = path.stat().st_ino
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        self._thread.start()

    def close(self):
        with self._condition:
            self._accepting, self._stopped = False, True
            self._condition.notify_all()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join()
            self._server = None
            path = self.identity.address
            if path.is_socket() and path.lstat().st_ino == self._inode:
                path.unlink()


def slot_request(target: SlotIdentity, action: str = "status", *, previous: dict | None = None,
                 timeout: float = 10) -> dict:
    private_directory(target.root)
    node = target.address.lstat()
    if not stat.S_ISSOCK(node.st_mode) or node.st_uid != os.geteuid() or node.st_mode & 0o077:
        raise ReleaseBlocked("unsafe_control_socket")
    payload = dict(target.target(), action=action)
    if previous is not None:
        payload.update(boot=previous["boot"], revision=previous["revision"])
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(timeout)
        sock.connect(str(target.address))
        pid = _peer(sock)
        sock.sendall(_wire(payload))
        with sock.makefile("rb") as reader:
            reply = _receive(reader)
    if ("error" in reply or any(reply.get(k) != v for k, v in target.target().items())
            or reply.get("pid") != pid or not isinstance(reply.get("blockers"), dict)
            or (previous is not None and reply["boot"] != previous["boot"])):
        raise ReleaseBlocked("unconfirmed_control_request")
    return reply
