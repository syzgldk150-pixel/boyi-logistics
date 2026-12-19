"""Bounded, query-free diagnostics for interactive reads and worker activity."""

from __future__ import annotations

import contextvars
import json
import math
import queue
import re
import threading
import time
import uuid
from collections import Counter, defaultdict, deque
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
_worker = contextvars.ContextVar("measured_read_stage", default=None)
_events = queue.Queue(maxsize=2048)
_started = False
_counters = Counter()
_counter_lock = threading.Lock()


def count(name: str, amount: int = 1) -> None:
    """Only process-level counts. Never accept user or resource identifiers."""
    if not _started or name not in _COUNTERS:
        return
    with _counter_lock:
        _counters[name] += amount


_COUNTERS = frozenset({
    "pool_new", "pool_reused", "pool_idle_ping", "pool_drop",
    "driver_print_empty", "driver_sign_empty", "driver_print_claimed", "driver_sign_claimed",
    "ocr_accepted", "ocr_finished", "ocr_handler_errors", "ocr_http_attempts", "ocr_http_retries",
    "ocr_http_failures", "ocr_http_ms", "ocr_wait_ms", "ocr_run_ms", "ocr_memory_pause",
    "summary_inline_pages", "summary_skipped_pages", "browser_busy", "browser_started",
})


def _take_counters():
    with _counter_lock:
        values = dict(_counters)
        _counters.clear()
        return values


class PhaseTimer:
    """Durations only, with a fixed category supplied by the Direct dispatcher."""

    def __init__(self, group):
        self.event = {"direct_group": group}
        self._phase, self._at = "wait", time.monotonic()

    def next(self, phase):
        now = time.monotonic()
        self.event[self._phase + "_ms"] = round((now - self._at) * 1000, 1)
        self._at, self._phase = now, phase

    def finish(self):
        self.next("done")
        emit(self.event)


def measured_worker(name, function, *args, **kwargs):
    """Capture only a numeric stage of this read when crossing a thread boundary."""
    record = _current.get()

    def run():
        token = _current.set(record)
        worker_token = _worker.set(name.removesuffix("_ms"))
        try:
            with stage(name):
                return function(*args, **kwargs)
        finally:
            _worker.reset(worker_token)
            _current.reset(token)
    return run


def measured_read(function, /, *args, **kwargs):
    """Count upstream attempts per worker without collecting URLs or payloads."""
    record, prefix = _current.get(), _worker.get()
    if record is None or prefix is None:
        return function(*args, **kwargs)
    key = prefix + "_requests"
    record[key] = record.get(key, 0) + 1
    with stage(prefix + "_http_ms"):
        return function(*args, **kwargs)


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
                counters = _take_counters()
                if counters:
                    _write(directory, {"counters": counters})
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
