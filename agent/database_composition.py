"""Database lifetime, including the exclusive owner of Direct interruption recovery."""
from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import AsyncExitStack, suppress
from typing import Callable

from shared.async_work import drain_thread
from shared.connection_pool import PooledConnectionFactory
from shared.orchestration_repository import OrchestrationRepository

logger = logging.getLogger("agent.database")
# GET_LOCK is server-wide. Distinct databases on a test server may run independently.
_LOCK = "CONCAT('boyi:direct:', LEFT(SHA2(DATABASE(), 256), 48))"


class AgentLease:
    """One non-pooled session, never reconnected or handed to a transaction."""

    def __init__(self, connect):
        self.connect = connect
        self.connection = None
        self._lock = threading.Lock()

    def acquire(self) -> None:
        self.connection = self.connect()
        with self.connection.cursor() as cursor:
            cursor.execute(f"SELECT GET_LOCK({_LOCK}, 0) AS acquired")
            if (cursor.fetchone() or {}).get("acquired") != 1:
                raise RuntimeError("Agent database already owned or exclusive lock unavailable")

    def check(self) -> None:
        with self._lock, self.connection.cursor() as cursor:
            cursor.execute(f"SELECT IS_USED_LOCK({_LOCK}) = CONNECTION_ID() AS owned")
            if (cursor.fetchone() or {}).get("owned") != 1:
                raise RuntimeError("Agent exclusive database session lost")

    def close(self) -> None:
        # Closing this dedicated session releases the lock, including on process exit.
        if self.connection is not None and self.connection.open:
            self.connection.close()

    async def monitor(self, on_loss: Callable[[], None], *, interval: float = 15) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await drain_thread(self.check)
            except Exception:
                logger.critical("Agent database ownership lost; stopping service")
                on_loss()
                return


async def _stop_monitor(task: asyncio.Task) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def open_database(stack: AsyncExitStack, connect, on_loss):
    lease = AgentLease(lambda: connect(lease=True))
    stack.push_async_callback(drain_thread, lease.close)
    await drain_thread(lease.acquire)
    monitor = asyncio.create_task(lease.monitor(on_loss), name="agent-database-lease")
    stack.push_async_callback(_stop_monitor, monitor)
    pool = PooledConnectionFactory(connect)
    stack.push_async_callback(drain_thread, pool.close)
    repository = OrchestrationRepository(pool)
    version = await drain_thread(repository.validate_mysql8)
    await drain_thread(repository.validate_schema)
    logger.info("Orchestration persistence ready mysql=%s", version)
    return pool, repository, lease
