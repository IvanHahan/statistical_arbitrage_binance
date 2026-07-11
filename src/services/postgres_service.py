"""PostgresService — owns the shared asyncpg connection pool lifecycle."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, AsyncGenerator

from src.infra.db import DatabasePool
from src.services.service import Service, ServiceStatus

if TYPE_CHECKING:
    import asyncpg


class PostgresService(Service):
    """Owns the shared :class:`~src.infra.db.DatabasePool` lifecycle.

    Not a loop-owner — overrides :meth:`start` / :meth:`stop` directly
    since opening and closing a pool is a point-in-time action.

    The pool object itself is constructed earlier (by ``Runner`` via
    :func:`~src.infra.db.init_db`); this service only calls
    :meth:`~src.infra.db.DatabasePool.initialize` and
    :meth:`~src.infra.db.DatabasePool.close` so the registry can
    supervise startup and shutdown order.
    """

    def __init__(self, pool: DatabasePool) -> None:
        """Initialize the service with an existing pool handle.

        Args:
            pool: The shared :class:`DatabasePool` instance (typically
                ``runner.db``).
        """
        super().__init__(service_id="postgres", name="Postgres")
        self._pool = pool

    @property
    def pool(self) -> DatabasePool:
        """The shared connection pool."""
        return self._pool

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator["asyncpg.Connection", None]:
        """Borrow one connection from the pool."""
        async with self._pool.acquire() as conn:
            yield conn

    async def _run(self) -> None:
        """Unused — PostgresService uses start/stop overrides."""
        raise NotImplementedError("PostgresService uses start/stop overrides")

    async def start(self) -> None:
        """Open the connection pool. Idempotent."""
        if self.status == ServiceStatus.RUNNING:
            return
        self._mark_starting()
        await self._pool.initialize()
        self._mark_running()

    async def stop(self) -> None:
        """Close the connection pool. Idempotent."""
        if self.status in (ServiceStatus.STOPPED, ServiceStatus.PAUSED):
            return
        await self._pool.close()
        self._mark_stopped()


__all__ = ["PostgresService"]
