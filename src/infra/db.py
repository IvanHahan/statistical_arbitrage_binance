"""Database connection pooling and management for TimescaleDB.

Provides asyncpg connection pool with async context managers and health checks.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Dict, Optional

import asyncpg
from loguru import logger
from pydantic import Field
from pydantic_settings import BaseSettings as PydanticBaseSettings


async def _validate_connection_setup(connection: "asyncpg.Connection") -> None:
    """asyncpg pool ``setup`` callback: prove the connection is live.

    asyncpg's ``PoolConnectionHolder.acquire`` runs this on every acquire.
    A successful ``SELECT 1`` means the server-side auth state and TCP
    socket are both healthy. If the connection was server-killed since
    last use (auth flood, OOM, ``pg_terminate_backend``), asyncpg's
    socket is still open from the client side and ``is_closed()``
    returns False, so without this check the pool would hand out a
    dead connection and the next query would fail with the cached
    ``password authentication failed`` error forever. When this
    callback raises, asyncpg's ``PoolConnectionHolder.acquire`` closes
    the bad connection; the next ``acquire`` opens a fresh one and
    re-authenticates. The pool self-heals within one query of the
    poisoned connection.

    Cost: one extra round-trip per acquire (~1ms on a healthy LAN).
    """
    await connection.execute("SELECT 1")


class DatabaseConfig(PydanticBaseSettings):
    """Database configuration settings.

    Per ADR-006: the config carries an explicit per-mode host/port/db_name
    pair (``testnet_*`` / ``live_*``) plus a ``testnet: bool`` flag the
    runner flips on ``Runner.switch_mode``. The legacy single ``host`` /
    ``port`` / ``name`` attributes are kept as derived ``@property``
    views that read from the active pair — same external contract, real
    per-mode state underneath. Env-var binding uses the project-wide
    ``env_nested_delimiter = "__"`` (ADR-005 § Decision 2):

    - ``DATABASE__TESTNET_HOST`` / ``DATABASE__TESTNET_PORT`` / ``DATABASE__TESTNET_DB_NAME``
    - ``DATABASE__LIVE_HOST`` / ``DATABASE__LIVE_PORT`` / ``DATABASE__LIVE_DB_NAME``

    Only the runner should write ``self.testnet``; all other code reads
    the derived properties. A reviewer who spots a write outside the
    runner is looking at a bug.
    """

    testnet_host: str = Field(
        default="localhost", description="TimescaleDB host (testnet mode)"
    )
    testnet_port: int = Field(
        default=5432, description="TimescaleDB port (testnet mode)"
    )
    testnet_db_name: str = Field(
        default="trading_db", description="TimescaleDB database name (testnet mode)"
    )
    live_host: str = Field(
        default="localhost", description="TimescaleDB host (live mode)"
    )
    live_port: int = Field(
        default=5433, description="TimescaleDB port (live mode)"
    )
    live_db_name: str = Field(
        default="trading_db", description="TimescaleDB database name (live mode)"
    )
    testnet: bool = Field(
        default=True,
        description=(
            "Active mode flag. Runner is the only legitimate writer; "
            "all other code reads host/port/name/url (derived)."
        ),
    )

    user: str = Field(default="postgres", description="Database user")
    password: str = Field(default="postgres", description="Database password")

    # Connection pool settings
    min_pool_size: int = Field(default=5, description="Minimum connection pool size")
    max_pool_size: int = Field(default=20, description="Maximum connection pool size")
    pool_timeout: int = Field(default=30, description="Pool timeout in seconds")

    # TimescaleDB specific settings
    timescaledb: Optional[Dict[str, Any]] = Field(
        default=None, description="TimescaleDB specific configuration"
    )

    @property
    def host(self) -> str:
        """Active host, derived from the testnet flag (ADR-006)."""
        return self.testnet_host if self.testnet else self.live_host

    @property
    def port(self) -> int:
        """Active port, derived from the testnet flag (ADR-006)."""
        return self.testnet_port if self.testnet else self.live_port

    @property
    def name(self) -> str:
        """Active database name, derived from the testnet flag (ADR-006)."""
        return self.testnet_db_name if self.testnet else self.live_db_name

    @property
    def url(self) -> str:
        """Get PostgreSQL connection URL for the active mode."""
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.name}"

    @property
    def async_url(self) -> str:
        """Get asyncpg connection URL for the active mode."""
        return f"postgresql+asyncpg://{self.user}:{self.password}@{self.host}:{self.port}/{self.name}"

    class Config:
        env_prefix = "database_"
        env_nested_delimiter = "__"


class DatabasePool:
    """Async connection pool for PostgreSQL/TimescaleDB with asyncpg."""

    def __init__(
        self,
        config: DatabaseConfig,
        min_size: int = 5,
        max_size: int = 20,
        timeout: float = 10.0,
    ):
        """Initialize the connection pool.

        Args:
            config: Database configuration with host, port, name, user, password
            min_size: Minimum number of connections to maintain
            max_size: Maximum number of connections in pool
            timeout: Connection timeout in seconds
        """
        self.config = config
        self.min_size = min_size
        self.max_size = max_size
        self.timeout = timeout
        self._pool: Optional[asyncpg.Pool] = None

    async def initialize(self) -> None:
        """Initialize the connection pool.

        Raises:
            asyncpg.PostgresError: If connection to database fails
        """
        try:
            logger.info(
                f"Initializing connection pool to {self.config.host}:{self.config.port}/{self.config.name}"
            )
            if not self._pool:
                self._pool = await asyncpg.create_pool(
                    host=self.config.host,
                    port=self.config.port,
                    database=self.config.name,
                    user=self.config.user,
                    password=self.config.password,
                    min_size=self.min_size,
                    max_size=self.max_size,
                    timeout=self.timeout,
                    command_timeout=self.timeout,
                    setup=_validate_connection_setup,
                )
                logger.info("Connection pool initialized successfully")
        except asyncpg.PostgresError as e:
            logger.error(f"Failed to initialize connection pool: {e}")
            raise

    async def close(self) -> None:
        """Close all connections in the pool."""
        if self._pool:
            await self._pool.close()
            logger.info("Connection pool closed")

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator[asyncpg.Connection, None]:
        """Acquire a connection from the pool.

        Yields:
            asyncpg.Connection: A database connection

        Raises:
            RuntimeError: If pool is not initialized
            asyncpg.PostgresError: If connection acquisition fails
        """
        if not self._pool:
            raise RuntimeError(
                "Connection pool not initialized. Call initialize() first."
            )

        connection = await self._pool.acquire()
        try:
            yield connection
        finally:
            await self._pool.release(connection)

    async def health_check(self) -> dict[str, any]:
        """Check database connectivity and health.

        Returns:
            Dictionary with status and latency information

        Example:
            {
                "status": "ok",
                "latency_ms": 2.5,
                "version": "15.4 on x86_64-pc-linux-gnu"
            }
        """
        if not self._pool:
            return {"status": "error", "message": "Pool not initialized"}

        try:
            start = asyncio.get_event_loop().time()
            async with self.acquire() as conn:
                version = await conn.fetchval("SELECT version()")
            elapsed_ms = (asyncio.get_event_loop().time() - start) * 1000

            return {
                "status": "ok",
                "latency_ms": round(elapsed_ms, 2),
                "version": version,
            }
        except Exception as e:
            logger.error(f"Health check failed: {e}")
            return {"status": "error", "message": str(e)}

    async def execute(self, query: str, *args, **kwargs) -> None:
        """Execute a query without returning results.

        Args:
            query: SQL query string
            *args: Query parameters
        """
        async with self.acquire() as conn:
            await conn.execute(query, *args, **kwargs)

    async def fetch(self, query: str, *args, **kwargs) -> list:
        """Fetch all results from a query.

        Args:
            query: SQL query string
            *args: Query parameters

        Returns:
            List of records
        """
        async with self.acquire() as conn:
            return await conn.fetch(query, *args, **kwargs)

    async def fetchval(self, query: str, *args, **kwargs) -> any:
        """Fetch a single scalar value.

        Args:
            query: SQL query string
            *args: Query parameters

        Returns:
            Scalar value
        """
        async with self.acquire() as conn:
            return await conn.fetchval(query, *args, **kwargs)

    async def fetchrow(self, query: str, *args, **kwargs) -> Optional[dict]:
        """Fetch a single row.

        Args:
            query: SQL query string
            *args: Query parameters

        Returns:
            Single record or None
        """
        async with self.acquire() as conn:
            return await conn.fetchrow(query, *args, **kwargs)


# Global pool instance
_db_pool: Optional[DatabasePool] = None


def init_db(config: DatabaseConfig) -> DatabasePool:
    """Initialize the global database pool.

    Args:
        config: Database configuration

    Returns:
        Initialized DatabasePool instance
    """
    global _db_pool
    _db_pool = DatabasePool(config)
    return _db_pool


def get_db_pool() -> DatabasePool:
    """Get the global database pool.

    Returns:
        DatabasePool instance

    Raises:
        RuntimeError: If pool is not initialized
    """
    if _db_pool is None:
        raise RuntimeError("Database pool not initialized. Call init_db() first.")
    return _db_pool


async def close_db() -> None:
    """Close the global database pool."""
    global _db_pool
    if _db_pool:
        await _db_pool.close()
        _db_pool = None
