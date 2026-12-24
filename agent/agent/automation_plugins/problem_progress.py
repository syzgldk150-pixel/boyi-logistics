"""Invocation-local, Host-only observations for self-pickup feedback."""
from __future__ import annotations

from contextvars import ContextVar
from threading import Lock


class SelfPickupProgress:
    """Only an independent readback of the same creation may confirm a ticket."""

    def __init__(self, invocation_id, selected):
        self.invocation_id = invocation_id
        self._states = dict.fromkeys(selected, "not_attempted")
        self._pending = {}
        self._lock = Lock()

    def started(self, bill):
        with self._lock:
            if bill in self._states:
                self._states[bill] = "unknown"
                self._pending.pop(bill, None)

    def failed(self, bill):
        with self._lock:
            if bill in self._states:
                self._states[bill] = "failed"

    def created(self, account, identity, *, reused):
        bill = identity["bill_code"]
        with self._lock:
            if self._states.get(bill) == "unknown":
                self._pending[bill] = (account, identity, "skipped" if reused else "uploaded")

    def verified(self, account, identity):
        bill = identity["bill_code"]
        with self._lock:
            pending = self._pending.pop(bill, None)
            if pending and pending[:2] == (account, identity):
                self._states[bill] = pending[2]

    def attach(self, result):
        # Never trust a package-supplied summary, including on error paths.
        data = dict(result["data"]) if isinstance(result.get("data"), dict) else {}
        data.pop("item_results", None)
        with self._lock:
            if any(state != "not_attempted" for state in self._states.values()):
                data["item_results"] = [
                    {"bill_code": bill, "status": state} for bill, state in self._states.items()
                ]
        return {**result, "data": data}


# A Broker socket handler runs in a different asyncio task. The grant captures
# this object at issue time and passes it only to the matching Host invocation.
PICKUP_PROGRESS: ContextVar[SelfPickupProgress | None] = ContextVar("pickup_progress", default=None)
