"""Aggregate timings for startup and release activation, without SQL or arguments."""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import psutil
from pymysql.connections import Connection

logger = logging.getLogger("agent.release")


@dataclass
class Counters:
    connections: int = 0
    queries: int = 0
    query_ns: int = 0


_current: ContextVar[Counters | None] = ContextVar("release_phase", default=None)


def _pss_kib() -> int | None:
    try:
        return psutil.Process().memory_full_info().pss // 1024
    except (psutil.Error, OSError, AttributeError, NotImplementedError):
        # Timing is diagnostic only. Resource admission still uses host MemAvailable.
        return None


@contextmanager
def release_phase(name: str):
    start = time.monotonic_ns()
    counters = Counters()
    token = _current.set(counters)
    status = "failed"
    try:
        yield counters
        status = "ok"
    finally:
        _current.reset(token)
        if logger.isEnabledFor(logging.INFO):
            elapsed_ms = (time.monotonic_ns() - start) // 1_000_000
            pss = _pss_kib()
            logger.info(
                "release_phase=%s status=%s elapsed_ms=%d connections=%d queries=%d query_ms=%d pss_kib=%s",
                name, status, elapsed_ms, counters.connections, counters.queries, counters.query_ns // 1_000_000,
                pss if pss is not None else "unavailable",
            )


class MeasuredConnection(Connection):
    """Count physical connects and query calls only in the current async context."""

    def connect(self, *args, **kwargs):
        counters = _current.get()
        if counters is not None:
            counters.connections += 1
        return super().connect(*args, **kwargs)

    def query(self, *args, **kwargs):
        counters = _current.get()
        if counters is None:
            return super().query(*args, **kwargs)
        counters.queries += 1
        start = time.monotonic_ns()
        try:
            return super().query(*args, **kwargs)
        finally:
            counters.query_ns += time.monotonic_ns() - start
