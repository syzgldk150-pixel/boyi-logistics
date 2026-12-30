"""One writer, two service slots. Journal before every ownership boundary."""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from shared.release_slot import (
    ReleaseBlocked, SlotIdentity, SlotRefused, driver_poll_only, private_directory, safe_counts, slot_request,
)

SERVICES = ("agent", "console")


def require_release_lock(root: Path, fd: int = 9) -> None:
    """Re-lock the open description inherited from the release shell."""
    import fcntl

    path = root.parent / "release.lock"
    try:
        if path.is_symlink() or not path.is_file() or not os.path.samestat(os.fstat(fd), path.stat()):
            raise ReleaseBlocked("missing_release_lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise ReleaseBlocked("missing_release_lock") from None


def atomic_json(path: Path, data: dict) -> None:
    private_directory(path.parent)
    handle, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as output:
            json.dump(data, output, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, path)
        parent = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(temp).unlink(missing_ok=True)


def _private_bytes(path: Path) -> bytes:
    private_directory(path.parent)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
            or info.st_mode & 0o077 or info.st_size > 65536):
        raise ReleaseBlocked("unsafe_journal")
    # A file that vanishes after lstat is not evidence of a fresh installation.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if not os.path.samestat(info, os.fstat(fd)):
                raise ReleaseBlocked("unsafe_journal")
            raw = source.read(65537)
            final = path.lstat()
            if (not os.path.samestat(info, final) or info.st_ctime_ns != final.st_ctime_ns
                    or len(raw) != info.st_size):
                raise ReleaseBlocked("unsafe_journal")
            return raw
    except OSError:
        raise ReleaseBlocked("unsafe_journal") from None


def read_json(path: Path) -> dict:
    return json.loads(_private_bytes(path))


def identities(root, data):
    if (not isinstance(data, dict) or set(data) != set(SERVICES)
            or any(not isinstance(t, dict) or type(t.get("epoch")) is not int for t in data.values())):
        raise ReleaseBlocked("invalid_registry")
    result = {key: SlotIdentity(root=root, role="active", **value) for key, value in data.items()}
    if any(name != target.service for name, target in result.items()):
        raise ReleaseBlocked("registry_service_mismatch")
    return result


def manifest(slots):
    return {k: v.target() for k, v in slots.items()}


@dataclass(frozen=True)
class History:
    current: dict[str, SlotIdentity]
    previous: dict[str, SlotIdentity] | None
    record: dict | None
    registry_digest: str


def _require_history(ok):
    if not ok:
        raise ReleaseBlocked("registry_changed")


def _initial(slots):
    return (all(t.slot == "A" and t.epoch == 1 for t in slots.values())
            and slots["agent"].sha == slots["console"].sha)


def _scope(before, after):
    """A handover flips exactly the selected slots at one fresh epoch."""
    changed = [name for name in SERVICES if before[name] != after[name]]
    epoch = max(t.epoch for t in before.values()) + 1
    _require_history(changed and all(after[k].slot != before[k].slot and after[k].epoch == epoch for k in changed))
    return changed[0] if len(changed) == 1 else "shared"


def _history_file(path, *, optional=False):
    try:
        raw = _private_bytes(path)
    except FileNotFoundError:
        if optional:
            return None, None
        raise ReleaseBlocked("registry_changed") from None

    def unique(pairs):
        obj = dict(pairs)
        _require_history(len(obj) == len(pairs))
        return obj

    try:
        data = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ReleaseBlocked("registry_changed") from None
    _require_history(isinstance(data, dict))
    return data, raw


def read_history(root, *, unfinished="handover_needs_verification") -> History:
    """Read the terminal evidence together. A writer must hold the release flock."""
    record, _ = _history_file(root / "handover.json", optional=True)
    if record is not None and record.get("phase") not in ("complete", "aborted"):
        raise ReleaseBlocked(unfinished)
    active, raw = _history_file(root / "current.json")
    prior, _ = _history_file(root / "previous.json", optional=True)
    try:
        current = identities(root, active)
        previous = identities(root, prior) if prior is not None else None
        if record is None:
            _require_history(previous is None and _initial(current))
        else:
            old, new = (identities(root, record[k]) for k in ("old", "new"))
            _require_history(record["scope"] == _scope(old, new) and type(record["epoch"]) is int
                             and record["epoch"] == max(t.epoch for t in new.values()))
            if record["phase"] == "complete":
                _require_history(current == new and previous == old)
            else:
                # An abort keeps the previous successful pair, not its failed candidate.
                # Older controllers did not record that pair. Only a pristine initial
                # installation can prove that there was no previous release.
                _require_history(current == old)
                saved = record.get("previous_before")
                if previous is None:
                    _require_history(saved is None and _initial(current))
                else:
                    _require_history(saved is not None and previous == identities(root, saved))
                    _scope(previous, current)
    except (KeyError, TypeError, ValueError, ReleaseBlocked):
        raise ReleaseBlocked("registry_changed") from None
    return History(current, previous, record, hashlib.sha256(raw).hexdigest())


def confirmed_history(root, record):
    """Only report the digest of the exact registry reconciled with this result."""
    history = read_history(root)
    _require_history(record is not None and history.record == record)
    return history


def require_ready(status, state, *, idle=True):
    if status["state"] != state or status["accepting"] != (state == "active"):
        raise ReleaseBlocked("unexpected_slot_state")
    if idle and status["blockers"]:
        raise ReleaseBlocked("business_busy")


class Coordinator:
    """Caller holds the deploy flock. Never retry an unconfirmed activation."""

    def __init__(self, root: Path, platform):
        self.root = root
        self.platform = platform
        self.registry = root / "current.json"
        self.journal = root / "handover.json"
        self.previous = root / "previous.json"
        self.timings = {}
        self.failure = None
        self._transfer = None

    def _finish_handover(self):
        # Use only a monotonic start observed by this controller for these
        # exact candidates. A fresh recovery process cannot infer the gap.
        if self._transfer is None or "handover_ms" in self.record:
            return
        epoch, boots, start = self._transfer
        if epoch == self.record["epoch"] and boots == self.record["candidate_boots"]:
            self.record["handover_ms"] = round((time.monotonic() - start) * 1000)
        self._transfer = None

    def _lap(self, phase):
        now = time.monotonic_ns()
        self.timings[phase] = (now - self._last_ns) // 1_000_000
        self._last_ns = now

    def current(self):
        return identities(self.root, read_json(self.registry))

    def _record(self, phase):
        self.record["phase"] = phase
        atomic_json(self.journal, self.record)

    def _do(self, target, action):
        key = target.address
        old = self.status[key]
        try:
            answer = slot_request(target, action, previous=old, timeout=120)
            if answer["revision"] != old["revision"] + 1:
                raise ReleaseBlocked("stale_acknowledgement")
        except Exception as exc:
            reason = str(exc) if isinstance(exc, SlotRefused) else "unconfirmed_control_request"
            self._failure(target, action, reason, getattr(exc, "counts", None))
            raise
        self.status[key] = answer
        return answer

    def _failure(self, target, action, reason, counts):
        # Do not overwrite the original failure if recovery also fails.
        if self.failure is None:
            self.failure = dict(service=target.service, action=action, reason=reason, counts=safe_counts(counts))

    def _ready(self, target, data, state, idle=True):
        try:
            require_ready(data, state, idle=idle)
        except ReleaseBlocked as exc:
            self._failure(target, "inspect", str(exc), data.get("blockers"))
            raise

    def _inspect(self, target, state, idle=True):
        data = slot_request(target, timeout=15)
        before = self.status.get(target.address)
        if before and (before["boot"], before["revision"]) != (data["boot"], data["revision"]):
            raise ReleaseBlocked("slot_changed")
        self.status[target.address] = data
        self._ready(target, data, state, idle=idle)
        self.platform.check_pid(target, data["pid"])
        if hasattr(self.platform, "check_observation"):
            self.platform.check_observation(target, data)

    def _before_freeze(self, target):
        # Short driver queue polls can overlap the first read. Only observe again
        # while the incumbent is still serving. Never retry a slot transition.
        for attempt in range(5):
            self._inspect(target, "active", idle=False)
            data = self.status[target.address]
            counts = data["blockers"]
            if (target.service != "agent" or attempt == 4 or data["waiting"]
                    or not driver_poll_only(counts)):
                self._ready(target, data, "active")
                return
            time.sleep(.35)

    def _same_channels(self, before, after):
        # Managed Agents must explicitly prove the same consumer topology.
        # In particular, missing evidence on both sides is not agreement.
        modes = [self.status[slots["agent"].address]["evidence"].get("channel_modes")
                 for slots in (before, after)]
        if any(type(v) is not int or not 0 <= v <= 3 for v in modes) or modes[0] != modes[1]:
            raise ReleaseBlocked("channel_modes_mismatch")

    def check(self, scope):
        return self._check(scope, read_history(self.root).current)

    def _check(self, scope, slots):
        self.status = {}
        self.failure = None
        self.platform.check_resources(start=True, scope=scope)
        self.platform.verify_route(slots)
        for key in SERVICES:
            # Any Agent handover gates Console admission too. Console-only
            # releases never take the Agent lease or pause its schedules.
            if key == "agent" and scope != "console":
                self._before_freeze(slots[key])
            else:
                self._inspect(slots[key], "active", idle=key == "console")
        return slots

    def run(self, sha, scope, *, rollback=False):
        if scope not in (*SERVICES, "shared"):
            raise ReleaseBlocked("unknown_scope")
        self.record = None
        self.timings = {}
        self._last_ns = time.monotonic_ns()
        history = read_history(self.root)
        if rollback:
            if history.previous is None:
                raise ReleaseBlocked("nothing_to_rollback")
            scope = _scope(history.previous, history.current)
        before = self._check(scope, history.current)
        self._lap("slot_check")
        services = SERVICES if scope == "shared" else (scope,)
        after = dict(before)
        epoch = max(x.epoch for x in before.values()) + 1
        for name in services:
            new_sha = history.previous[name].sha if rollback else sha
            after[name] = replace(before[name], slot="B" if before[name].slot == "A" else "A",
                                  sha=new_sha, role="candidate", epoch=epoch)
        proof = self.platform.independent_snapshot(before, after)
        if not isinstance(proof, str) or not re.fullmatch("[0-9a-f]{64}", proof):
            raise ReleaseBlocked("independent_service_unverified")
        # Observation can take time. Reject drift without switching to a different rollback target.
        _require_history(read_history(self.root) == history)
        self.record = {"scope": scope, "epoch": epoch, "old": manifest(before), "new": manifest(after),
                       "previous_before": manifest(history.previous) if history.previous else None,
                       "independent_before": proof}
        self.record["boots"] = {k: self.status[v.address]["boot"] for k, v in before.items()}
        self.record["started"] = []
        self.record["activation_attempts"] = []
        self._record("preparing")
        started, gated = [], []
        activation_sent = False
        self._transfer = None
        try:
            self.platform.prepare(before, after, services)
            self._lap("slot_prepare")
            for key in services:
                candidate = after[key]
                self.platform.assert_inactive(candidate)
                # Materializing the release may have consumed the headroom
                # observed before prepare. Never journal an unstarted slot.
                self.platform.check_resources(start=not started, scope=scope)
                started.append(candidate)
                self.record["started"].append(key)
                self._record("preparing")
                self.platform.start(candidate)
                self._inspect(candidate, "standby")
                self.platform.check_resources(start=False)
                self._lap("slot_warm_" + key)
            self.record["candidate_boots"] = {k: self.status[after[k].address]["boot"] for k in services}
            self._record("ready")
            self.platform.preflight(scope)
            for key in services:
                self._inspect(after[key], "standby")
            freeze_order = ("console", "agent") if "agent" in services else ("console",)
            for key in freeze_order:
                if key == "agent":
                    self._before_freeze(before[key])
                else:
                    self._inspect(before[key], "active")
            self.platform.check_resources(start=False)
            if "agent" in services:
                self._same_channels(before, after)
            self._record("freezing")
            self._lap("slot_preflight")
            self._transfer = (epoch, self.record["candidate_boots"], time.monotonic())
            for key in freeze_order:
                gated.append(before[key])
                self._ready(before[key], self._do(before[key], "freeze"), "frozen")
            for old in gated:
                self._inspect(old, "frozen")
            self._lap("slot_freeze")
            if "console" in services:
                require_ready(self._do(after["console"], "promote"), "prepared")
            if "agent" in services:
                self.platform.last_guard()
                self._inspect(after["agent"], "standby")
                self._same_channels(before, after)
                self._record("releasing")
                require_ready(self._do(before["agent"], "release"), "released", idle=False)
                self._inspect(before["agent"], "released", idle=False)
                self._record("transferring")
                require_ready(self._do(after["agent"], "promote"), "prepared")
                self.platform.signed_health(after["agent"])
            self.platform.check_resources(start=False)
            for key in services:
                self._inspect(after[key], "prepared")
            self.platform.check_resources(start=False)
            # Never switch the public address to a standby. The stable Console
            # still gates requests while the new Agent takes ownership.
            self._lap("slot_promote")
            self._record("activating")
            activation_sent = True
            for key in services:
                self.record["activation_attempts"].append(key)
                self._record("activating")
                require_ready(self._do(after[key], "activate"), "active", idle=False)
                self._inspect(after[key], "active", idle=False)
            self._confirm_owner(before, after)
            self._lap("slot_activate")
            self._record("routing")
            self.platform.route(after)
            self.platform.verify_route(after)
            atomic_json(self.previous, manifest(before))
            atomic_json(self.registry, manifest(after))
            self._record("committed")
            self._do(before["console"], "thaw")
            self._finish_handover()
            self._lap("slot_route")
            self._record("draining")
            self.platform.verify_live(after)
            self._lap("slot_verify")
            self._retire(before, services)
            self._lap("slot_retire")
            self._complete(after)
            return self.record
        except BaseException:
            if self.failure:
                self.record["failure"] = {**self.failure, "phase": self.record["phase"]}
            if not activation_sent:
                self._abort(before, started, gated)
            # A missing acknowledgement is not proof of failure. Preserve all
            # state and require observation of the actual owner and route.
            raise

    def _complete(self, after):
        # Ownership and routes have already been verified. Only defer retirement
        # of files on a missing observation, never replay a committed activation.
        try:
            self.record["independent_ok"] = self.platform.independent_snapshot(after) == self.record["independent_before"]
        except Exception:
            self.record["independent_ok"] = False
        self._record("complete")

    def _abort(self, before, started, gated):
        release_possible = self.record["phase"] in ("releasing", "transferring", "activating", "aborting")
        self._record("aborting")
        self.platform.verify_route(before)

        def discard():
            for candidate in reversed(started):
                self.platform.stop(candidate)
                self.platform.assert_inactive(candidate)

        if release_possible:
            discard()
            self.platform.verify_route(before)
        for old in reversed(gated):
            state = slot_request(old)
            if state["boot"] != self.status[old.address]["boot"]:
                raise ReleaseBlocked("incumbent_changed")
            self.status[old.address] = state
            if state["state"] == "released":
                state = self._do(old, "reacquire")
            if state["state"] == "frozen":
                state = self._do(old, "thaw")
            require_ready(state, "active", idle=False)
            self._inspect(old, "active", idle=False)
        if not release_possible:
            discard()
        self._record("aborted")

    def _retire(self, before, services):
        if services:
            # Even an Agent-only switch can strand a buffered upload in an
            # old nginx worker before the request reaches the application.
            self.platform.drain_connections()
        if "agent" in services:
            deadline = time.monotonic() + 30
            while True:
                self._inspect(before["agent"], "released", idle=False)
                counts = self.status[before["agent"].address]["blockers"]
                if counts.get("status_unavailable"):
                    raise ReleaseBlocked("drain_status_unavailable")
                if not any(counts.get(k) for k in ("waiting_requests", "forwarding", "admitted_requests")):
                    break
                if time.monotonic() >= deadline:
                    raise ReleaseBlocked("agent_still_forwarding")
                time.sleep(.1)
        if "console" in services:
            old = before["console"]
            self._inspect(old, "active")
            require_ready(self._do(old, "freeze"), "frozen")
            if slot_request(old)["waiting"]:
                self._do(old, "thaw")
                raise ReleaseBlocked("old_console_waiters")
        for key in reversed(services):
            old = before[key]
            self._inspect(old, "released" if key == "agent" else "frozen", idle=key != "agent")
            self.platform.stop(old)
            self.platform.assert_inactive(old)


    def _confirm_owner(self, before, after):
        if before["agent"].target() == after["agent"].target():
            return
        self._inspect(before["agent"], "released", idle=False)
        self._inspect(after["agent"], "active", idle=False)
        previous = self.status[before["agent"].address]["evidence"]
        current = self.status[after["agent"].address]["evidence"]
        if current and (not current.get("owns_lock") or not current.get("business_started")
                        or previous.get("owner_id") != current.get("session_id")):
            raise ReleaseBlocked("ambiguous_owner")

    def resolve(self):
        """Reconcile a lost reply under the release flock. Never retry activation."""
        self.record, _ = _history_file(self.journal)
        phase = self.record.get("phase")
        if phase in ("complete", "aborted"):
            confirmed_history(self.root, self.record)
            return self.record
        before = identities(self.root, self.record["old"])
        after = identities(self.root, self.record["new"])
        services = tuple(k for k in SERVICES if before[k] != after[k])
        if not services or manifest(self.current()) not in (manifest(before), manifest(after)):
            raise ReleaseBlocked("registry_changed")
        self.status = {}

        def observe(target, boot):
            status = slot_request(target)
            if status["boot"] != boot:
                raise ReleaseBlocked("boot_changed_during_recovery")
            self.platform.check_pid(target, status["pid"])
            self.status[target.address] = status
            return status["state"]

        if phase in ("preparing", "ready", "freezing", "releasing", "transferring", "aborting"):
            if self.current() != before:
                raise ReleaseBlocked("registry_changed")
            old = []
            for key in ("console", "agent"):
                if key == "agent" and key not in services:
                    continue
                state = observe(before[key], self.record["boots"][key])
                if state not in ("active", "released", "frozen"):
                    raise ReleaseBlocked("ambiguous_old_slot")
                old.append(before[key])
            started = []
            for key in self.record["started"]:
                candidate = after[key]
                if self.platform.is_inactive(candidate):
                    continue
                status = slot_request(candidate)
                if status["state"] not in ("standby", "prepared"):
                    raise ReleaseBlocked("ambiguous_candidate")
                self.platform.check_pid(candidate, status["pid"])
                started.append(candidate)
            self._abort(before, started, old)
            return self.record
        if phase not in ("activating", "routing", "committed", "draining"):
            raise ReleaseBlocked("unknown_recovery_phase")
        if (phase == "activating" and "agent" in services
                and self.record["activation_attempts"] in ([], ["agent"])):
            candidate, old = after["agent"], before["agent"]
            state = observe(candidate, self.record["candidate_boots"]["agent"])
            if state in ("prepared", "uncertain"):
                # The Agent sets business_started *before* opening any side
                # effect. Never infer non-activation merely from a timeout.
                if observe(old, self.record["boots"]["agent"]) != "released":
                    raise ReleaseBlocked("unexpected_incumbent")
                actual = self.status[candidate.address]["evidence"]
                prior = self.status[old.address]["evidence"]
                if (actual.get("business_started") is not False or actual.get("owns_lock") is not True
                        or type(actual.get("session_id")) is not int
                        or actual.get("owner_id") != actual["session_id"]
                        or prior.get("owner_id") != actual["session_id"] or prior.get("owns_lock") is not False
                        or prior.get("business_started") is not False or self.current() != before):
                    raise ReleaseBlocked("activation_unconfirmed")
                if "console" in services:
                    if observe(after["console"], self.record["candidate_boots"]["console"]) != "prepared":
                        raise ReleaseBlocked("unexpected_console")
                if observe(before["console"], self.record["boots"]["console"]) != "frozen":
                    raise ReleaseBlocked("unexpected_console")
                self._abort(before, [after[k] for k in services], [before["console"], old])
                return self.record
        self.platform.verify_recovery(before, after)
        for key in services:
            state = observe(after[key], self.record["candidate_boots"][key])
            if state != "active":
                # A side-effecting command cannot be replayed. A prepared
                # Console may be activated only if no intent was ever logged.
                if (key != "console" or state != "prepared" or phase != "activating"
                        or key in self.record["activation_attempts"]):
                    raise ReleaseBlocked("activation_unconfirmed")
                self._confirm_owner(before, after)
                self.record["activation_attempts"].append(key)
                self._record("activating")
                self._do(after[key], "activate")
            self._inspect(after[key], "active", idle=False)
        if phase in ("activating", "routing"):
            if "agent" in services:
                observe(before["agent"], self.record["boots"]["agent"])
            self._confirm_owner(before, after)
            self._record("routing")
            self.platform.route(after)
            self.platform.verify_route(after)
            atomic_json(self.previous, manifest(before))
            atomic_json(self.registry, manifest(after))
            self._record("committed")
        if self.current() != after:
            raise ReleaseBlocked("commit_mismatch")
        self.platform.verify_route(after)
        if phase != "draining":
            console = before["console"]
            if observe(console, self.record["boots"]["console"]) == "frozen":
                self._do(console, "thaw")
            self._inspect(console, "active", idle=False)
            self._finish_handover()
            self._record("draining")
        self.platform.verify_live(after)
        remaining = []
        for key in services:
            old = before[key]
            if not self.platform.is_inactive(old):
                state = observe(old, self.record["boots"][key])
                if key == "console" and state == "frozen":
                    self._do(old, "thaw")
                remaining.append(key)
        self._retire(before, remaining)
        self._complete(after)
        return self.record
