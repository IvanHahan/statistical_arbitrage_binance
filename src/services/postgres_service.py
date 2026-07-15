"""PostgresService — owns the shared asyncpg connection pool lifecycle."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, AsyncGenerator

from src.infra.db import DatabasePool
from src.services.service import Service

if TYPE_CHECKING:
    import asyncpg


class PostgresService(Service):
    """Owns the shared :class:`~src.infra.db.DatabasePool` lifecycle."""

    def __init__(self, pool: DatabasePool) -> None:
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

    async def on_start(self) -> None:
        await self._pool.initialize()
        self._mark_running()

    async def on_stop(self) -> None:
        await self._pool.close()


__all__ = ["PostgresService"]
