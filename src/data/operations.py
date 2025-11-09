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


class PortfoliosCRUD:
    """CRUD operations for portfolio state snapshots."""

    @staticmethod
    async def insert_portfolio_snapshot(
        total_balance: float,
        cash_balance: float,
        equity_value: float,
        total_exposure: float,
        unrealized_pnl: float,
        realized_pnl: float,
        total_pnl: float,
        num_open_positions: int,
        num_closed_trades: int,
        daily_loss: float = 0.0,
        portfolio_return: float = 0.0,
    ) -> bool:
        """Insert a portfolio state snapshot for analytics.

        Args:
            total_balance: Current account balance
            cash_balance: Available cash
            equity_value: Value of open positions
            total_exposure: Total exposure as % of balance
            unrealized_pnl: P&L on open positions
            realized_pnl: P&L from closed trades
            total_pnl: Realized + unrealized P&L
            num_open_positions: Count of open positions
            num_closed_trades: Count of closed trades
            daily_loss: Daily loss so far
            portfolio_return: Return percentage

        Returns:
            True if successful

        Raises:
            Exception: If database operation fails
        """
        pool = await get_db_pool()

        # Use existing performance table to store portfolio snapshots
        query = """
            INSERT INTO trading.performance
            (portfolio_value, daily_pnl, total_trades, winning_trades)
            VALUES ($1, $2, $3, $4)
        """
        await pool.execute(
            query,
            Decimal(str(total_balance)),
            Decimal(str(total_pnl)),
            num_closed_trades,
            num_open_positions,
        )
        return True

    @staticmethod
    async def get_portfolio_history(days: int = 30, limit: int = 100) -> List[dict]:
        """Get historical portfolio snapshots.

        Args:
            days: Number of past days to query
            limit: Maximum records to return

        Returns:
            List of portfolio state records
        """
        pool = await get_db_pool()

        query = """
            SELECT date, portfolio_value, daily_pnl, drawdown, sharpe_ratio,
                   total_trades, winning_trades
            FROM trading.performance
            WHERE date >= CURRENT_DATE - INTERVAL '%d days'
            ORDER BY date DESC
            LIMIT %d
        """ % (
            days,
            limit,
        )

        rows = await pool.fetch(query)
        return [dict(row) for row in rows] if rows else []

    @staticmethod
    async def get_latest_portfolio_metrics() -> Optional[dict]:
        """Get the most recent portfolio snapshot.

        Returns:
            Latest portfolio metrics dict, or None
        """
        pool = await get_db_pool()

        query = """
            SELECT portfolio_value, daily_pnl, drawdown, sharpe_ratio,
                   total_trades, winning_trades, date
            FROM trading.performance
            ORDER BY date DESC
            LIMIT 1
        """

        row = await pool.fetchrow(query)
        return dict(row) if row else None


class PerformanceCRUD:
    """CRUD operations for performance metrics."""

    @staticmethod
    async def insert_performance(
        date: datetime,
        portfolio_value: float,
        daily_pnl: float,
        drawdown: float,
        sharpe_ratio: float,
        total_trades: int,
        winning_trades: int,
    ) -> bool:
        """Insert daily performance metrics.

        Args:
            date: Date for metrics
            portfolio_value: Portfolio value at end of day
            daily_pnl: Daily P&L
            drawdown: Daily drawdown
            sharpe_ratio: Sharpe ratio for period
            total_trades: Count of trades in period
            winning_trades: Count of winning trades

        Returns:
            True if successful
        """
        pool = await get_db_pool()

        query = """
            INSERT INTO trading.performance
            (date, portfolio_value, daily_pnl, drawdown, sharpe_ratio,
             total_trades, winning_trades)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
        """

        await pool.execute(
            query,
            date.date(),
            Decimal(str(portfolio_value)),
            Decimal(str(daily_pnl)),
            Decimal(str(drawdown)),
            Decimal(str(sharpe_ratio)),
            total_trades,
            winning_trades,
        )
        return True

    @staticmethod
    async def get_performance_range(
        start_date: datetime,
        end_date: datetime,
    ) -> List[dict]:
        """Get performance metrics for a date range.

        Args:
            start_date: Start date (inclusive)
            end_date: End date (inclusive)

        Returns:
            List of performance records
        """
        pool = await get_db_pool()

        query = """
            SELECT date, portfolio_value, daily_pnl, drawdown, sharpe_ratio,
                   total_trades, winning_trades
            FROM trading.performance
            WHERE date >= $1 AND date <= $2
            ORDER BY date ASC
        """

        rows = await pool.fetch(query, start_date.date(), end_date.date())
        return [dict(row) for row in rows] if rows else []

    @staticmethod
    async def get_monthly_summary(year: int, month: int) -> Optional[dict]:
        """Get aggregated performance for a month.

        Args:
            year: Year
            month: Month (1-12)

        Returns:
            Monthly summary dict or None
        """
        pool = await get_db_pool()

        query = """
            SELECT
                DATE_TRUNC('month', date)::date as month,
                SUM(daily_pnl) as total_pnl,
                AVG(sharpe_ratio) as avg_sharpe,
                MIN(drawdown) as max_drawdown,
                SUM(total_trades) as total_trades,
                SUM(winning_trades) as total_wins
            FROM trading.performance
            WHERE EXTRACT(YEAR FROM date) = $1
            AND EXTRACT(MONTH FROM date) = $2
            GROUP BY DATE_TRUNC('month', date)
        """

        row = await pool.fetchrow(query, year, month)
        return dict(row) if row else None

    @staticmethod
    async def get_avg_metrics(days: int = 30) -> Optional[dict]:
        """Get average performance metrics over past N days.

        Args:
            days: Number of past days

        Returns:
            Average metrics dict or None
        """
        pool = await get_db_pool()

        query = """
            SELECT
                AVG(daily_pnl) as avg_daily_pnl,
                AVG(sharpe_ratio) as avg_sharpe,
                AVG(drawdown) as avg_drawdown,
                COUNT(*) as days_tracked,
                SUM(total_trades) as total_trades,
                SUM(winning_trades) as total_wins,
                CAST(SUM(winning_trades) AS FLOAT) / NULLIF(SUM(total_trades), 0) as win_rate
            FROM trading.performance
            WHERE date >= CURRENT_DATE - INTERVAL '%d days'
        """ % (
            days,
        )

        row = await pool.fetchrow(query)
        return dict(row) if row else None


class ActivePairsCRUD:
    """CRUD operations for active pair positions."""

    @staticmethod
    async def create_active_pair(
        pair_id: str,
        symbol1: str,
        symbol2: str,
        leg1_side: str,
        leg1_quantity: Decimal,
        leg1_price: Decimal,
        leg1_order_id: Optional[str],
        leg1_client_order_id: Optional[str],
        leg2_side: str,
        leg2_quantity: Decimal,
        leg2_price: Decimal,
        leg2_order_id: Optional[str],
        leg2_client_order_id: Optional[str],
        z_score_entry: Decimal,
        correlation_entry: Optional[Decimal] = None,
        beta: Optional[Decimal] = None,
        strategy: str = "pairs_trading",
        session_id: Optional[str] = None,
    ) -> bool:
        """Create a new active pair position.

        Args:
            pair_id: Unique pair identifier (UUID)
            symbol1: First symbol (e.g., "BTCUSDT")
            symbol2: Second symbol (e.g., "ETHUSDT")
            leg1_side: Leg 1 side ("BUY" or "SELL")
            leg1_quantity: Leg 1 quantity
            leg1_price: Leg 1 fill price
            leg1_order_id: Leg 1 exchange order ID
            leg1_client_order_id: Leg 1 client order ID
            leg2_side: Leg 2 side ("BUY" or "SELL")
            leg2_quantity: Leg 2 quantity
            leg2_price: Leg 2 fill price
            leg2_order_id: Leg 2 exchange order ID
            leg2_client_order_id: Leg 2 client order ID
            z_score_entry: Z-score at entry
            correlation_entry: Correlation at entry
            beta: Hedge ratio at entry (symbol1_price = beta * symbol2_price)
            strategy: Strategy name
            session_id: Trading session ID

        Returns:
            True if successful

        Raises:
            Exception: If database operation fails (e.g., UNIQUE constraint violation)
        """
        pool = await get_db_pool()
        query = """
            INSERT INTO trading.active_pairs (
                pair_id, symbol1, symbol2,
                leg1_side, leg1_quantity, leg1_price, leg1_order_id, leg1_client_order_id,
                leg2_side, leg2_quantity, leg2_price, leg2_order_id, leg2_client_order_id,
                z_score_entry, correlation_entry, beta, strategy, session_id, status
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, 'OPEN')
        """
        await pool.execute(
            query,
            pair_id,
            symbol1,
            symbol2,
            leg1_side,
            leg1_quantity,
            leg1_price,
            leg1_order_id,
            leg1_client_order_id,
            leg2_side,
            leg2_quantity,
            leg2_price,
            leg2_order_id,
            leg2_client_order_id,
            z_score_entry,
            correlation_entry,
            beta,
            strategy,
            session_id,
        )
        return True

    @staticmethod
    async def get_active_pair_by_id(pair_id: str) -> Optional[dict]:
        """Get active pair by pair_id.

        Args:
            pair_id: Pair identifier

        Returns:
            Pair dict or None if not found
        """
        pool = await get_db_pool()
        query = """
            SELECT * FROM trading.active_pairs
            WHERE pair_id = $1 AND status = 'OPEN'
        """
        row = await pool.fetchrow(query, pair_id)
        return dict(row) if row else None

    @staticmethod
    async def get_active_pair_by_symbols(
        symbol1: str, symbol2: str, status: str = "OPEN"
    ) -> Optional[dict]:
        """Get active pair by symbols.

        Args:
            symbol1: First symbol
            symbol2: Second symbol
            status: Pair status (default: "OPEN")

        Returns:
            Pair dict or None if not found
        """
        pool = await get_db_pool()
        query = """
            SELECT * FROM trading.active_pairs
            WHERE symbol1 = $1 AND symbol2 = $2 AND status = $3
        """
        row = await pool.fetchrow(query, symbol1, symbol2, status)
        return dict(row) if row else None

    @staticmethod
    async def check_active_pair_exists(symbol1: str, symbol2: str) -> bool:
        """Check if an active pair exists for given symbols.

        Args:
            symbol1: First symbol
            symbol2: Second symbol

        Returns:
            True if active pair exists (status = 'OPEN')
        """
        pool = await get_db_pool()
        query = """
            SELECT EXISTS(
                SELECT 1 FROM trading.active_pairs
                WHERE symbol1 = $1 AND symbol2 = $2 AND status = 'OPEN'
            ) AS exists
        """
        row = await pool.fetchrow(query, symbol1, symbol2)
        return row["exists"] if row else False

    @staticmethod
    async def update_pair_status(
        pair_id: str,
        status: str,
        z_score_exit: Optional[Decimal] = None,
        exit_reason: Optional[str] = None,
        realized_pnl: Optional[Decimal] = None,
    ) -> bool:
        """Update pair status and exit information.

        Args:
            pair_id: Pair identifier
            status: New status ("CLOSING", "CLOSED", "FAILED")
            z_score_exit: Z-score at exit
            exit_reason: Exit reason ("MEAN_REVERSION", "TIMEOUT", "STOP_LOSS", "MANUAL")
            realized_pnl: Realized P&L when closed

        Returns:
            True if successful
        """
        pool = await get_db_pool()

        # Build dynamic query based on what's being updated
        updates = ["status = $2", "updated_at = NOW()"]
        params = [pair_id, status]
        param_idx = 3

        if z_score_exit is not None:
            updates.append(f"z_score_exit = ${param_idx}")
            params.append(z_score_exit)
            param_idx += 1

        if exit_reason is not None:
            updates.append(f"exit_reason = ${param_idx}")
            params.append(exit_reason)
            param_idx += 1

        if realized_pnl is not None:
            updates.append(f"realized_pnl = ${param_idx}")
            params.append(realized_pnl)
            param_idx += 1

        if status in ("CLOSED", "FAILED"):
            updates.append("exit_time = NOW()")

        query = f"""
            UPDATE trading.active_pairs
            SET {', '.join(updates)}
            WHERE pair_id = $1
        """

        await pool.execute(query, *params)
        return True

    @staticmethod
    async def close_pair(
        pair_id: str,
        z_score_exit: Decimal,
        exit_reason: str,
        realized_pnl: Decimal,
    ) -> bool:
        """Close an active pair position.

        Args:
            pair_id: Pair identifier
            z_score_exit: Z-score at exit
            exit_reason: Exit reason
            realized_pnl: Realized P&L

        Returns:
            True if successful
        """
        return await ActivePairsCRUD.update_pair_status(
            pair_id=pair_id,
            status="CLOSED",
            z_score_exit=z_score_exit,
            exit_reason=exit_reason,
            realized_pnl=realized_pnl,
        )

    @staticmethod
    async def get_all_open_pairs() -> List[dict]:
        """Get all open pair positions.

        Returns:
            List of pair dicts
        """
        pool = await get_db_pool()
        query = """
            SELECT * FROM trading.active_pairs
            WHERE status = 'OPEN'
            ORDER BY entry_time DESC
        """
        rows = await pool.fetch(query)
        return [dict(row) for row in rows]

    @staticmethod
    async def get_pair_count(status: Optional[str] = None) -> int:
        """Get count of pairs by status.

        Args:
            status: Filter by status (None = all statuses)

        Returns:
            Count of pairs
        """
        pool = await get_db_pool()

        if status:
            query = """
                SELECT COUNT(*) as count
                FROM trading.active_pairs
                WHERE status = $1
            """
            row = await pool.fetchrow(query, status)
        else:
            query = """
                SELECT COUNT(*) as count
                FROM trading.active_pairs
            """
            row = await pool.fetchrow(query)

        return row["count"] if row else 0

    @staticmethod
    async def get_pair_history(
        symbol1: Optional[str] = None,
        symbol2: Optional[str] = None,
        limit: int = 100,
    ) -> List[dict]:
        """Get historical pair trades.

        Args:
            symbol1: Filter by first symbol (optional)
            symbol2: Filter by second symbol (optional)
            limit: Maximum number of records

        Returns:
            List of pair dicts
        """
        pool = await get_db_pool()

        conditions = []
        params = []
        param_idx = 1

        if symbol1:
            conditions.append(f"symbol1 = ${param_idx}")
            params.append(symbol1)
            param_idx += 1

        if symbol2:
            conditions.append(f"symbol2 = ${param_idx}")
            params.append(symbol2)
            param_idx += 1

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        query = f"""
            SELECT * FROM trading.active_pairs
            {where_clause}
            ORDER BY entry_time DESC
            LIMIT ${param_idx}
        """
        params.append(limit)

        rows = await pool.fetch(query, *params)
        return [dict(row) for row in rows]
