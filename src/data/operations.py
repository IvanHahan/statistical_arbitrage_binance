"""CRUD operations for market data (OHLCV candles).

Providing high-level operations for inserting and querying market data
stored in TimescaleDB hypertables.
"""

import json
from datetime import datetime
from decimal import Decimal
from typing import List, Optional

from src.data.db import get_db_pool


class MarketDataCRUD:
    """CRUD operations for market data."""

    @staticmethod
    async def insert_candle(
        symbol: str,
        timestamp: datetime,
        open_price: Decimal,
        high_price: Decimal,
        low_price: Decimal,
        close_price: Decimal,
        volume: Decimal,
    ) -> bool:
        """Insert a single OHLCV candle.

        Args:
            symbol: Trading symbol (e.g., 'BTCUSDT')
            timestamp: Candle timestamp
            open_price: Open price
            high_price: High price
            low_price: Low price
            close_price: Close price
            volume: Trading volume

        Returns:
            True if successful

        Raises:
            Exception: If database operation fails
        """
        pool = await get_db_pool()
        query = """
            INSERT INTO trading.market_data (timestamp, symbol, open, high, low, close, volume)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
        """
        await pool.execute(
            query,
            timestamp,
            symbol,
            open_price,
            high_price,
            low_price,
            close_price,
            volume,
        )
        return True

    @staticmethod
    async def insert_candles(
        candles: List[dict],
    ) -> int:
        """Insert multiple OHLCV candles in batch.

        Args:
            candles: List of candle dicts with keys:
                    symbol, timestamp, open, high, low, close, volume

        Returns:
            Number of rows inserted

        Raises:
            Exception: If database operation fails
        """
        if not candles:
            return 0

        pool = await get_db_pool()
        query = """
            INSERT INTO trading.market_data (timestamp, symbol, open, high, low, close, volume)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
        """

        count = 0
        async with pool.acquire() as conn:
            for candle in candles:
                await conn.execute(
                    query,
                    candle["timestamp"],
                    candle["symbol"],
                    candle["open"],
                    candle["high"],
                    candle["low"],
                    candle["close"],
                    candle["volume"],
                )
                count += 1

        return count

    @staticmethod
    async def insert_tick(
        symbol: str,
        timestamp: datetime,
        price: float,
        volume: float,
        bid: float = 0.0,
        ask: float = 0.0,
    ) -> bool:
        """Insert a single tick of market data.

        Args:
            symbol: Trading symbol (e.g., 'BTCUSDT')
            timestamp: Tick timestamp
            price: Last trade price
            volume: Trade volume
            bid: Bid price
            ask: Ask price

        Returns:
            True if successful

        Raises:
            Exception: If database operation fails
        """
        pool = await get_db_pool()
        query = """
            INSERT INTO trading.market_data (timestamp, symbol, open, high, low, close, volume, bid, ask)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
        """
        await pool.execute(
            query,
            timestamp,
            symbol,
            price,
            price,  # Using price for OHLC when storing tick data
            price,
            price,
            volume,
            bid,
            ask,
        )
        return True

    @staticmethod
    async def insert_ticks(
        ticks: List[dict],
    ) -> int:
        """Insert multiple ticks of market data in batch.

        Args:
            ticks: List of tick dicts with keys:
                   symbol, timestamp, price, volume, bid, ask

        Returns:
            Number of rows inserted

        Raises:
            Exception: If database operation fails
        """
        if not ticks:
            return 0

        pool = await get_db_pool()
        query = """
            INSERT INTO trading.market_data (timestamp, symbol, open, high, low, close, volume, bid, ask)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
        """

        count = 0
        async with pool.acquire() as conn:
            for tick in ticks:
                await conn.execute(
                    query,
                    tick["timestamp"],
                    tick["symbol"],
                    tick["price"],
                    tick["price"],
                    tick["price"],
                    tick["price"],
                    tick["volume"],
                    tick.get("bid", 0.0),
                    tick.get("ask", 0.0),
                )
                count += 1

        return count

    @staticmethod
    async def get_candles(
        symbol: str,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: int = 100,
    ) -> List[dict]:
        """Query market data candles for a symbol.

        Args:
            symbol: Trading symbol to query
            start_time: Start time filter (inclusive)
            end_time: End time filter (inclusive)
            limit: Maximum number of records to return

        Returns:
            List of candle records
        """
        pool = await get_db_pool()

        if start_time and end_time:
            query = """
                SELECT timestamp, symbol, open, high, low, close, volume, created_at
                FROM trading.market_data
                WHERE symbol = $1 AND timestamp >= $2 AND timestamp <= $3
                ORDER BY timestamp DESC
                LIMIT $4
            """
            rows = await pool.fetch(query, symbol, start_time, end_time, limit)
        elif start_time:
            query = """
                SELECT timestamp, symbol, open, high, low, close, volume, created_at
                FROM trading.market_data
                WHERE symbol = $1 AND timestamp >= $2
                ORDER BY timestamp DESC
                LIMIT $3
            """
            rows = await pool.fetch(query, symbol, start_time, limit)
        else:
            query = """
                SELECT timestamp, symbol, open, high, low, close, volume, created_at
                FROM trading.market_data
                WHERE symbol = $1
                ORDER BY timestamp DESC
                LIMIT $2
            """
            rows = await pool.fetch(query, symbol, limit)

        return [dict(row) for row in rows] if rows else []

    @staticmethod
    async def get_latest_candle(symbol: str) -> Optional[dict]:
        """Get the latest candle for a symbol.

        Args:
            symbol: Trading symbol

        Returns:
            Latest candle record or None
        """
        pool = await get_db_pool()
        query = """
            SELECT timestamp, symbol, open, high, low, close, volume, created_at
            FROM trading.market_data
            WHERE symbol = $1
            ORDER BY timestamp DESC
            LIMIT 1
        """
        row = await pool.fetchrow(query, symbol)
        return dict(row) if row else None

    @staticmethod
    async def count_candles(symbol: Optional[str] = None) -> int:
        """Count market data records.

        Args:
            symbol: Optional symbol to filter by

        Returns:
            Total count
        """
        pool = await get_db_pool()
        if symbol:
            return await pool.fetchval(
                "SELECT COUNT(*) FROM trading.market_data WHERE symbol = $1", symbol
            )
        else:
            return await pool.fetchval("SELECT COUNT(*) FROM trading.market_data")

    @staticmethod
    async def delete_candles(symbol: Optional[str] = None) -> int:
        """Delete market data records (use with caution).

        Args:
            symbol: Optional symbol to filter by. If None, deletes all.

        Returns:
            Number of rows deleted
        """
        pool = await get_db_pool()
        if symbol:
            result = await pool.fetchval(
                "DELETE FROM trading.market_data WHERE symbol = $1",
                symbol,
            )
        else:
            result = await pool.fetchval("DELETE FROM trading.market_data")
        return result or 0


class TradesCRUD:
    """CRUD operations for trades."""

    @staticmethod
    async def insert_trade(
        symbol: str,
        side: str,
        quantity: Decimal,
        price: Decimal,
        commission: Decimal = Decimal("0"),
        strategy: Optional[str] = None,
        order_id: Optional[str] = None,
    ) -> int:
        """Insert a trade record.

        Args:
            symbol: Trading symbol
            side: 'BUY' or 'SELL'
            quantity: Trade quantity
            price: Execution price
            commission: Trading commission
            strategy: Strategy that generated the trade
            order_id: Exchange order ID

        Returns:
            Trade ID

        Raises:
            ValueError: If side is invalid
        """
        if side not in ("BUY", "SELL"):
            raise ValueError(f"Invalid side: {side}")

        pool = await get_db_pool()
        query = """
            INSERT INTO trading.trades (symbol, side, quantity, price, commission, strategy, order_id)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING id
        """
        trade_id = await pool.fetchval(
            query,
            symbol,
            side,
            quantity,
            price,
            commission,
            strategy,
            order_id,
        )
        return trade_id

    @staticmethod
    async def get_trades(
        symbol: Optional[str] = None,
        limit: int = 100,
    ) -> List[dict]:
        """Query trade records.

        Args:
            symbol: Optional symbol to filter by
            limit: Maximum records to return

        Returns:
            List of trade records
        """
        pool = await get_db_pool()

        if symbol:
            query = """
                SELECT id, timestamp, symbol, side, quantity, price, commission, strategy, order_id
                FROM trading.trades
                WHERE symbol = $1
                ORDER BY timestamp DESC
                LIMIT $2
            """
            rows = await pool.fetch(query, symbol, limit)
        else:
            query = """
                SELECT id, timestamp, symbol, side, quantity, price, commission, strategy, order_id
                FROM trading.trades
                ORDER BY timestamp DESC
                LIMIT $1
            """
            rows = await pool.fetch(query, limit)

        return [dict(row) for row in rows] if rows else []

    @staticmethod
    async def count_trades(symbol: Optional[str] = None) -> int:
        """Count trade records.

        Args:
            symbol: Optional symbol to filter by

        Returns:
            Total count
        """
        pool = await get_db_pool()
        if symbol:
            return await pool.fetchval(
                "SELECT COUNT(*) FROM trading.trades WHERE symbol = $1", symbol
            )
        else:
            return await pool.fetchval("SELECT COUNT(*) FROM trading.trades")


class SignalsCRUD:
    """CRUD operations for trading signals."""

    @staticmethod
    async def insert_signal(
        strategy: str,
        symbol: str,
        signal: str,
        strength: Optional[Decimal] = None,
        metadata: Optional[dict] = None,
    ) -> int:
        """Insert a trading signal.

        Args:
            strategy: Strategy name
            symbol: Trading symbol
            signal: 'BUY', 'SELL', or 'HOLD'
            strength: Signal strength (0-1)
            metadata: Additional signal metadata

        Returns:
            Signal ID

        Raises:
            ValueError: If signal type is invalid
        """
        if signal not in ("BUY", "SELL", "HOLD"):
            raise ValueError(f"Invalid signal: {signal}")

        pool = await get_db_pool()
        query = """
            INSERT INTO trading.signals (strategy, symbol, signal, strength, metadata)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id
        """
        # Convert metadata dict to JSON string for JSONB column
        metadata_json = json.dumps(metadata) if metadata else None
        signal_id = await pool.fetchval(
            query,
            strategy,
            symbol,
            signal,
            strength,
            metadata_json,
        )
        return signal_id

    @staticmethod
    async def get_signals(
        strategy: Optional[str] = None,
        symbol: Optional[str] = None,
        limit: int = 100,
    ) -> List[dict]:
        """Query trading signals.

        Args:
            strategy: Optional strategy name to filter
            symbol: Optional symbol to filter
            limit: Maximum records to return

        Returns:
            List of signal records
        """
        pool = await get_db_pool()

        if strategy and symbol:
            query = """
                SELECT id, timestamp, strategy, symbol, signal, strength, metadata
                FROM trading.signals
                WHERE strategy = $1 AND symbol = $2
                ORDER BY timestamp DESC
                LIMIT $3
            """
            rows = await pool.fetch(query, strategy, symbol, limit)
        elif strategy:
            query = """
                SELECT id, timestamp, strategy, symbol, signal, strength, metadata
                FROM trading.signals
                WHERE strategy = $1
                ORDER BY timestamp DESC
                LIMIT $2
            """
            rows = await pool.fetch(query, strategy, limit)
        elif symbol:
            query = """
                SELECT id, timestamp, strategy, symbol, signal, strength, metadata
                FROM trading.signals
                WHERE symbol = $1
                ORDER BY timestamp DESC
                LIMIT $2
            """
            rows = await pool.fetch(query, symbol, limit)
        else:
            query = """
                SELECT id, timestamp, strategy, symbol, signal, strength, metadata
                FROM trading.signals
                ORDER BY timestamp DESC
                LIMIT $1
            """
            rows = await pool.fetch(query, limit)

        return [dict(row) for row in rows] if rows else []

    @staticmethod
    async def count_signals(
        strategy: Optional[str] = None,
        symbol: Optional[str] = None,
    ) -> int:
        """Count signal records.

        Args:
            strategy: Optional strategy to filter
            symbol: Optional symbol to filter

        Returns:
            Total count
        """
        pool = await get_db_pool()

        if strategy and symbol:
            return await pool.fetchval(
                "SELECT COUNT(*) FROM trading.signals WHERE strategy = $1 AND symbol = $2",
                strategy,
                symbol,
            )
        elif strategy:
            return await pool.fetchval(
                "SELECT COUNT(*) FROM trading.signals WHERE strategy = $1",
                strategy,
            )
        elif symbol:
            return await pool.fetchval(
                "SELECT COUNT(*) FROM trading.signals WHERE symbol = $1",
                symbol,
            )
        else:
            return await pool.fetchval("SELECT COUNT(*) FROM trading.signals")
