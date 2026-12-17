"""Database lifetime, including the exclusive owner of Direct interruption recovery."""
from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import AsyncExitStack, suppress
from typing import Callable

from agent.release_safety import read_only_session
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
        self._lock = threading.RLock()
        self.suspended = False

    def acquire(self) -> None:
        with self._lock:
            if self.connection is not None and self.connection.open:
                raise RuntimeError("Agent already has an ownership session")
            connection = self.connect()
            try:
                with connection.cursor() as cursor:
                    cursor.execute(f"SELECT GET_LOCK({_LOCK}, 0) AS acquired")
                    if (cursor.fetchone() or {}).get("acquired") != 1:
                        raise RuntimeError("Agent database already owned or exclusive lock unavailable")
                self.connection = connection
                self.suspended = False
            except BaseException:
                connection.close()
                raise

    def check(self) -> None:
        with self._lock:
            if self.suspended or self.connection is None:
                raise RuntimeError("Agent has no active ownership session")
            with self.connection.cursor() as cursor:
                cursor.execute(f"SELECT IS_USED_LOCK({_LOCK}) = CONNECTION_ID() AS owned")
                if (cursor.fetchone() or {}).get("owned") != 1:
                    raise RuntimeError("Agent exclusive database session lost")

    def evidence(self, pool) -> dict:
        """An observer must query MySQL even after this instance let go of its lock."""
        with self._lock:
            if self.suspended:
                with pool() as connection, connection.cursor() as cursor:
                    cursor.execute(f"SELECT IS_USED_LOCK({_LOCK}) AS owner_id")
                    owner = cursor.fetchone()["owner_id"]
                    connection.rollback()
                session = None
            else:
                with self.connection.cursor() as cursor:
                    cursor.execute(f"SELECT IS_USED_LOCK({_LOCK}) AS owner_id, CONNECTION_ID() AS session_id")
                    row = cursor.fetchone()
                    owner, session = row["owner_id"], row["session_id"]
            return {"owner_id": owner, "session_id": session, "owns_lock": session is not None and session == owner}

    def release(self) -> None:
        with self._lock:
            self.check()
            with self.connection.cursor() as cursor:
                cursor.execute(f"SELECT RELEASE_LOCK({_LOCK}) AS released")
                if (cursor.fetchone() or {}).get("released") != 1:
                    raise RuntimeError("Agent database ownership release not confirmed")
            self.suspended = True
            self.connection.close()

    def _monitor_owner(self) -> None:
        with self._lock:
            if not self.suspended:
                self.check()

    def close(self) -> None:
        with self._lock:
            if self.connection is not None and self.connection.open:
                self.connection.close()

    async def monitor(self, on_loss: Callable[[], None], *, interval: float = 15) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await drain_thread(self._monitor_owner)
            except Exception:
                logger.critical("Agent database ownership lost; stopping service")
                on_loss()
                return


async def _stop_monitor(task: asyncio.Task) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


class ReleasePool:
    """A prewarmed runtime keeps the factory identity, never its old sessions."""

    def __init__(self, connect, *, read_only: bool):
        self._connect = connect
        self.read_only = read_only
        self._pool = PooledConnectionFactory(self._read_only if read_only else connect)

    def _read_only(self):
        return read_only_session(self._connect())

    def set_read_only(self, value: bool):
        if value != self.read_only:
            previous = self._pool
            self._pool = PooledConnectionFactory(self._read_only if value else self._connect)
            self.read_only = value
            previous.close()

    def unpooled(self):
        return self._pool.unpooled()

    def __call__(self):
        return self._pool()

    def close(self):
        self._pool.close()


async def open_database(stack: AsyncExitStack, connect, on_loss, *, standby: bool | None = None):
    lease = AgentLease(lambda: connect(lease=True))
    stack.push_async_callback(drain_thread, lease.close)
    if standby:
        lease.suspended = True
    else:
        await drain_thread(lease.acquire)
    monitor = asyncio.create_task(lease.monitor(on_loss), name="agent-database-lease")
    stack.push_async_callback(_stop_monitor, monitor)
    pool = PooledConnectionFactory(connect) if standby is None else ReleasePool(connect, read_only=standby)
    stack.push_async_callback(drain_thread, pool.close)
    repository = OrchestrationRepository(pool)
    version = await drain_thread(repository.validate_mysql8)
    await drain_thread(repository.validate_schema)
    logger.info("Orchestration persistence ready mysql=%s", version)
    return pool, repository, lease
