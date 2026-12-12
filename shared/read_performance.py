"""Bounded, query-free diagnostics for the interactive read routes only."""

from __future__ import annotations

import contextvars
import json
import math
import queue
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from shared.redaction import redact_text

# (Agent deadline, Console upstream deadline). Browser deadlines live with the page.
BUDGETS = {"summary": (45, 50), "items": (45, 50), "pending": (45, 50),
           "catalog": (15, 18), "output": (8, 10)}
_ROUTES = {
    "/monitoring/summary": "summary", "/monitoring/items": "items",
    "/customer-service/pending-summary": "pending", "/automations/tasks/output": "output",
    "/automations": "catalog", "/workspaces/automations": "catalog",
    "/internal/v1/admin/monitoring/snapshot": "summary",
    "/internal/v1/admin/monitoring/items": "items",
    "/internal/v1/admin/customer-service/pending": "pending",
    "/internal/v1/automation/plugins/catalog": "catalog",
    "/health": "health",
}
_current = contextvars.ContextVar("interactive_read", default=None)
_events = queue.Queue(maxsize=2048)
_started = False
MAX_DAY_BYTES = 8 * 1024 * 1024


def route_name(path: str) -> str | None:
    path = path.partition("?")[0].rstrip("/")
    if re.fullmatch(r"/internal/v1/automation-invocations/[^/]+", path):
        return "output"
    return _ROUTES.get(path)


def request_id():
    record = _current.get()
    return record["id"] if record else None


def emit(event):
    if _started:
        try:
            _events.put_nowait(event)
        except queue.Full:
            pass  # Never block a request on the diagnostics sink.


@contextmanager
def trace(route, correlation):
    # Record only numeric durations, a fixed route label and an opaque trace id.
    if not route:
        yield None
        return
    correlation = correlation if re.fullmatch(r"[0-9a-f]{32}", correlation or "") else uuid.uuid4().hex
    record = {"route": route, "id": correlation, "status": 500}
    token = _current.set(record)
    start = time.monotonic()
    try:
        yield record
    finally:
        _current.reset(token)
        record["ms"] = round((time.monotonic() - start) * 1000, 1)
        emit(dict(record))


@contextmanager
def stage(name):
    start = time.monotonic()
    try:
        yield
    finally:
        record = _current.get()
        if record is not None:
            record[name] = round(record.get(name, 0) + (time.monotonic() - start) * 1000, 1)


def mark_dispatch():
    record = _current.get()
    if record is not None:
        record["_dispatch"] = time.monotonic()


def worker_started(key="queue_ms"):
    record = _current.get()
    if record is not None:
        start = record.pop("_dispatch", None)
        if start is not None:
            record[key] = round((time.monotonic() - start) * 1000, 1)


def _write(directory, event):
    today = date.today()
    path = directory / f"reads-{today}.jsonl"
    if not path.exists():
        directory.mkdir(parents=True, exist_ok=True)
        for old in directory.glob("reads-????-??-??.jsonl"):
            if old.stem[6:] < str(today - timedelta(days=13)):
                old.unlink(missing_ok=True)
    elif path.stat().st_size >= MAX_DAY_BYTES:
        return
    data = {k: v for k, v in event.items() if not k.startswith("_")}
    with path.open("a", encoding="utf-8") as out:
        out.write(redact_text(json.dumps({"ts": int(time.time()), **data}, separators=(",", ":"))) + "\n")


def _writer(directory):
    samples = defaultdict(lambda: deque(maxlen=4096))
    end = time.monotonic() + 60
    while True:
        try:
            if time.monotonic() >= end:
                end = time.monotonic() + 60
                previous, samples = samples, defaultdict(lambda: deque(maxlen=4096))
                for route, times in previous.items():
                    values = sorted(times)
                    _write(directory, {"minute": route, "n": len(values), **{
                        f"p{p}_ms": values[math.ceil(len(values) * p / 100) - 1] for p in (50, 95, 99)
                    }})
            event = _events.get(timeout=max(0, end - time.monotonic()))
            if "route" in event:
                samples[event["route"]].append(event["ms"])
            _write(directory, event)
        except queue.Empty:
            continue
        except OSError:
            time.sleep(1)


def start_writer(directory):
    global _started
    if not _started:
        threading.Thread(target=_writer, args=(Path(directory),), daemon=True, name="read-metrics").start()
        _started = True
