"""Observe interactive reads independently of the scheduler and business database."""

from __future__ import annotations

import asyncio
import os
import time
from contextlib import suppress
from pathlib import Path

import psutil
from starlette.responses import JSONResponse

from shared import read_performance as metrics
from shared.contracts import api_failure
from shared.worker_capacity import available_mib


class ReadMiddleware:
    """Only bound reads with small, non-streaming JSON responses. Never replay writes."""

    def __init__(self, app):
        self.app = app
        self.draining = set()

    def _finished(self, task):
        self.draining.discard(task)
        if not task.cancelled():
            task.exception()  # Consume late exceptions without emitting request data.

    async def __call__(self, scope, receive, send):
        route = metrics.route_name(scope["path"]) if scope["type"] == "http" and scope["method"] == "GET" else None
        if not route:
            return await self.app(scope, receive, send)
        rid = dict(scope["headers"]).get(b"x-request-id", b"").decode("ascii", errors="replace")
        started = expired = False
        with metrics.trace(route, rid) as record:
            async def respond(message):
                nonlocal started
                if expired:
                    return
                if message["type"] == "http.response.start":
                    started = True
                    record["status"] = message["status"]
                    message["headers"] = [*message.get("headers", []), (b"x-request-id", record["id"].encode())]
                with metrics.stage("send_ms"):
                    await send(message)

            budget = metrics.BUDGETS.get(route)
            if not budget:
                return await self.app(scope, receive, respond)
            # Starlette may wait for a synchronous worker when cancellation is
            # requested. Stop forwarding its result at the deadline, independently
            # of worker cleanup. Never start a replacement operation here.
            task = asyncio.create_task(self.app(scope, receive, respond))
            try:
                done, _ = await asyncio.wait({task}, timeout=budget[0])
                if done:
                    return task.result()
            finally:
                if not task.done():
                    expired = True
                    self.draining.add(task)
                    task.add_done_callback(self._finished)
                    task.cancel()
            if started:
                raise asyncio.TimeoutError("read response exceeded its deadline")
            record["status"] = 504
            response = JSONResponse(api_failure("agent_timeout", "读取超时，请稍后重试。"), status_code=504,
                                    headers={"X-Request-ID": record["id"]})
            await response(scope, receive, send)


def _memory():
    values = {}
    for entry in Path("/proc/vmstat").read_text().splitlines():
        key, value = entry.split()
        if key in {"pswpin", "pswpout"}:
            values[key] = int(value)
    for entry in Path("/proc/self/status").read_text().splitlines():
        if entry.startswith(("VmRSS:", "VmSwap:")):
            key, value, _ = entry.split()
            values[key[:-1] + "_kib"] = int(value)
    values["majflt"] = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[9])
    available = available_mib()
    if available is not None:
        values["available_kib"] = available * 1024
    with suppress(OSError, ValueError, IndexError):
        with Path("/proc/self/smaps_rollup").open() as rollup:
            for line in rollup:
                if line.startswith("Pss:"):
                    values["Pss_kib"] = int(line.split()[1])
                    break
    with suppress(psutil.Error):
        children = psutil.Process().children(recursive=True)
        total = browsers = 0
        complete = True
        for child in children:
            try:
                rss = child.memory_info().rss // 1024
                total += rss
                if child.name().lower().startswith(("chrome", "chromium", "headless_shell")):
                    browsers += rss
            except psutil.NoSuchProcess:
                continue
            except psutil.Error:
                complete = False
        if complete:
            values.update(children_rss_kib=total, browser_rss_kib=browsers)
    return values


async def sample_loop():
    previous = {}
    peak = 0
    due = time.monotonic()
    while True:
        if time.monotonic() >= due:
            due = time.monotonic() + 60
            with suppress(OSError, ValueError, IndexError):
                current = await asyncio.to_thread(_memory)
                if previous:
                    values = {k: v if k.endswith("_kib") else v - previous[k] for k, v in current.items()
                              if k.endswith("_kib") or k in previous}
                    if "pswpin" in values and "pswpout" in values:
                        pages = values["pswpin"] + values["pswpout"]
                        values["swap_pressure"] = int(pages * os.sysconf("SC_PAGE_SIZE") >= 32 * 1024 * 1024)
                    metrics.emit({"loop_lag_max_ms": round(peak * 1000, 1), **values})
                previous = current
            peak = 0
        before = time.monotonic()
        await asyncio.sleep(1)
        peak = max(peak, time.monotonic() - before - 1)
