"""Admission barrier shared by scheduler threads and Agent event loops."""
from __future__ import annotations

import asyncio
import threading
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

from shared.async_work import drain_future


class Admission:
    def __init__(self):
        self._lock = threading.Lock()
        self._running = Counter()
        self._frozen = False

    def enter(self, name: str) -> bool:
        with self._lock:
            if self._frozen:
                return False
            self._running[name] += 1
            return True

    def leave(self, name: str) -> None:
        with self._lock:
            if self._running[name] <= 0:
                raise RuntimeError("unbalanced release activity")
            self._running[name] -= 1
            if not self._running[name]:
                del self._running[name]

    def counts(self) -> dict[str, int]:
        with self._lock:
            return dict(+self._running)

    def freeze(self) -> dict[str, int]:
        with self._lock:
            if not any(self._running.values()):
                self._frozen = True
            return dict(+self._running)

    def thaw(self):
        with self._lock:
            self._frozen = False


admission = Admission()


class DeliveryStatus:
    """Track only the current inbox event, including its to_thread workers."""

    def __init__(self):
        self._lock = threading.Lock()
        self._pending = 0
        self._failed = False

    def begin(self):
        with self._lock:
            self._pending += 1

    def finish(self, confirmed):
        with self._lock:
            self._pending -= 1
            self._failed |= not confirmed

    def confirmed(self):
        with self._lock:
            return not self._failed and not self._pending


current_delivery: ContextVar[DeliveryStatus | None] = ContextVar("channel_delivery", default=None)


@contextmanager
def delivery_scope():
    status = DeliveryStatus()
    token = current_delivery.set(status)
    try:
        yield status
    finally:
        current_delivery.reset(token)


@contextmanager
def activity(name: str):
    accepted = admission.enter(name)
    try:
        yield accepted
    finally:
        if accepted:
            admission.leave(name)


def scheduled(name: str):
    """Skip new scheduler ticks while frozen. Drain existing ticks through final commit."""
    def decorate(function):
        @wraps(function)
        async def run(*args, **kwargs):
            with activity(name) as accepted:
                if not accepted:
                    return False
                return await drain_future(asyncio.create_task(function(*args, **kwargs)))
        return run
    return decorate
