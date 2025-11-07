"""Database utilities for integration tests."""

from typing import Any, Dict, List, Optional

import asyncpg


class DatabaseHelper:
    """Helper for querying database in tests."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 5432,
        database: str = "trading_db",
        user: str = "postgres",
        password: str = "postgres",
    ):
        """Initialize database helper.

        Args:
            host: Database host
            port: Database port
            database: Database name
            user: Database user
            password: Database password
        """
        self.connection_string = (
            f"postgresql://{user}:{password}@{host}:{port}/{database}"
        )
        self.pool: Optional[asyncpg.Pool] = None

    async def connect(self) -> None:
        """Create connection pool."""
        self.pool = await asyncpg.create_pool(
            self.connection_string, min_size=1, max_size=5
        )

    async def disconnect(self) -> None:
        """Close connection pool."""
        if self.pool:
            await self.pool.close()

    async def query(self, sql: str, *args) -> List[Dict[str, Any]]:
        """Execute SELECT query.

        Args:
            sql: SQL query
            *args: Query parameters

        Returns:
            List of result rows as dictionaries
        """
        if not self.pool:
            raise RuntimeError("Not connected. Call connect() first.")

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(sql, *args)
            return [dict(row) for row in rows]

    async def execute(self, sql: str, *args) -> None:
        """Execute non-SELECT query.

        Args:
            sql: SQL query
            *args: Query parameters
        """
        if not self.pool:
            raise RuntimeError("Not connected. Call connect() first.")

        async with self.pool.acquire() as conn:
            await conn.execute(sql, *args)

    async def get_latest_market_data(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Get latest market data records.

        Args:
            limit: Number of records to fetch

        Returns:
            List of market data records
        """
        sql = """
            SELECT * FROM market_data
            ORDER BY timestamp DESC
            LIMIT $1
        """
        return await self.query(sql, limit)

    async def get_signal_count(self) -> int:
        """Get total number of trading signals generated.

        Returns:
            Count of signals
        """
        result = await self.query("SELECT COUNT(*) as count FROM signals")
        return result[0]["count"] if result else 0

    async def get_latest_signals(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Get latest trading signals.

        Args:
            limit: Number of signals to fetch

        Returns:
            List of signal records
        """
        sql = """
            SELECT * FROM signals
            ORDER BY created_at DESC
            LIMIT $1
        """
        return await self.query(sql, limit)

    async def get_orders(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Get latest orders.

        Args:
            limit: Number of orders to fetch

        Returns:
            List of order records
        """
        sql = """
            SELECT * FROM orders
            ORDER BY created_at DESC
            LIMIT $1
        """
        return await self.query(sql, limit)

    async def get_positions(self) -> List[Dict[str, Any]]:
        """Get current open positions.

        Returns:
            List of position records
        """
        sql = """
            SELECT * FROM positions
            WHERE status = 'open'
            ORDER BY created_at DESC
        """
        return await self.query(sql)

    async def get_portfolio_value(self) -> Optional[float]:
        """Get current portfolio value.

        Returns:
            Portfolio value or None if not available
        """
        sql = """
            SELECT portfolio_value FROM portfolio
            ORDER BY timestamp DESC
            LIMIT 1
        """
        result = await self.query(sql)
        return result[0]["portfolio_value"] if result else None

    async def clear_test_data(self) -> None:
        """Clear all test data from database.

        WARNING: Only use for testing!
        """
        tables = [
            "signals",
            "orders",
            "positions",
            "market_data",
            "portfolio",
        ]

        for table in tables:
            try:
                await self.execute(f"TRUNCATE TABLE {table} CASCADE")
            except Exception:
                # Table might not exist in this schema
                pass
