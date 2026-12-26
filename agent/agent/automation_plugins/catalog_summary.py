"""Batch only pending, already authorized reads of the shared administrator catalog."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from starlette.concurrency import run_in_threadpool


class CatalogSummaryBatch:
    """One database snapshot per burst, with no cache after the read begins.

    A lifecycle mutation can commit while a slow query is in progress. A reader
    arriving then must not join the old snapshot, even for the same module.
    """

    def __init__(self, *, window_seconds: float = 0.09) -> None:
        self._window = window_seconds
        self._pending: dict[tuple, asyncio.Task[bytes]] = {}

    async def read(self, scope: tuple, render: Callable[[], bytes]) -> bytes:
        key = (asyncio.get_running_loop(), *scope)
        task = self._pending.get(key)
        if task is None:
            task = asyncio.create_task(self._collect(key, render))
            self._pending[key] = task
            # Consume a late exception even when every browser has navigated away.
            task.add_done_callback(self._finished)
        # Closing one tab must not cancel the read for other authorized callers.
        return await asyncio.shield(task)

    @staticmethod
    def _finished(task: asyncio.Task[bytes]) -> None:
        if not task.cancelled():
            task.exception()

    async def _collect(self, key: tuple, render: Callable[[], bytes]) -> bytes:
        try:
            await asyncio.sleep(self._window)
        finally:
            # Seal membership *before* obtaining a connection or reading a row.
            self._pending.pop(key, None)
        return await run_in_threadpool(render)
