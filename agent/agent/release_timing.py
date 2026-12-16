"""Aggregate timings for startup and release activation, without SQL or arguments."""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from pymysql.connections import Connection

logger = logging.getLogger("agent.release")


@dataclass
class Counters:
    connections: int = 0
    queries: int = 0
    query_ns: int = 0


_current: ContextVar[Counters | None] = ContextVar("release_phase", default=None)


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
        logger.info(
            "release_phase=%s status=%s elapsed_ms=%d connections=%d queries=%d query_ms=%d",
            name, status, (time.monotonic_ns() - start) // 1_000_000,
            counters.connections, counters.queries, counters.query_ns // 1_000_000,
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
