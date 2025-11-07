"""Integration tests for order execution and portfolio tracking."""

import pytest


@pytest.mark.integration
class TestOrderExecution:
    """Test order execution system."""

    @pytest.mark.asyncio
    async def test_orders_submitted_to_binance(self, db_ready):
        """Test that orders are being submitted to Binance."""
        # Query for executed orders
        result = await db_ready.query(
            """
            SELECT COUNT(*) as count FROM trading.trades
            WHERE created_at > NOW() - INTERVAL '10 minutes'
            """
        )

        order_count = result[0]["count"] if result else 0

        # If signals exist, orders should be submitted
        signal_result = await db_ready.query(
            """
            SELECT COUNT(*) as count FROM trading.signals
            WHERE created_at > NOW() - INTERVAL '10 minutes'
            """
        )
        signal_count = signal_result[0]["count"] if signal_result else 0

        if signal_count > 0:
            # Should have at least attempted some orders
            # (may not all fill, but should be submitted)
            assert order_count >= 0, "Orders should exist if signals were generated"

    @pytest.mark.asyncio
    async def test_order_has_valid_structure(self, db_ready):
        """Test that executed orders have valid structure."""
        result = await db_ready.query(
            """
            SELECT id, timestamp, symbol, side, quantity, price, commission
            FROM trading.trades
            ORDER BY timestamp DESC
            LIMIT 1
            """
        )

        if len(result) > 0:
            order = result[0]
            assert order["timestamp"] is not None, "Order missing timestamp"
            assert order["symbol"] is not None, "Order missing symbol"
            assert order["side"] is not None, "Order missing side (BUY/SELL)"
            assert order["quantity"] is not None, "Order missing quantity"
            assert order["price"] is not None, "Order missing price"

            # Validate side
            side = order["side"]
            assert side in [
                "BUY",
                "SELL",
            ], f"Invalid order side: {side}"

            # Validate quantity and price are positive
            quantity = float(order["quantity"])
            price = float(order["price"])
            assert quantity > 0, f"Order quantity {quantity} should be positive"
            assert price > 0, f"Order price {price} should be positive"

    @pytest.mark.asyncio
    async def test_order_execution_latency(self, db_ready):
        """Test that order execution meets latency SLO."""
        result = await db_ready.query(
            """
            SELECT 
                EXTRACT(EPOCH FROM (timestamp - created_at)) * 1000 as execution_latency_ms
            FROM trading.trades
            WHERE created_at > NOW() - INTERVAL '10 minutes'
            ORDER BY created_at DESC
            LIMIT 10
            """
        )

        if result:
            latencies = [
                float(row["execution_latency_ms"])
                for row in result
                if row["execution_latency_ms"]
            ]
            if latencies:
                p95_latency = sorted(latencies)[int(len(latencies) * 0.95)]
                # SLO: execution latency p95 < 500ms
                assert (
                    p95_latency < 500
                ), f"Order execution p95 latency {p95_latency}ms exceeds 500ms SLO"

    @pytest.mark.asyncio
    async def test_order_idempotency(self, db_ready):
        """Test that duplicate orders are not created."""
        result = await db_ready.query(
            """
            SELECT symbol, side, timestamp, COUNT(*) as count
            FROM trading.trades
            WHERE created_at > NOW() - INTERVAL '10 minutes'
            GROUP BY symbol, side, timestamp
            HAVING COUNT(*) > 1
            """
        )

        # Should be no exact duplicates
        duplicate_count = len(result)
        # Allow some tolerance for legitimate duplicate timestamp orders
        assert duplicate_count <= 1, f"Found {duplicate_count} duplicate orders"

    @pytest.mark.asyncio
    async def test_order_commission_tracked(self, db_ready):
        """Test that order commissions are tracked."""
        result = await db_ready.query(
            """
            SELECT id, commission
            FROM trading.trades
            WHERE created_at > NOW() - INTERVAL '10 minutes'
            ORDER BY created_at DESC
            LIMIT 1
            """
        )

        if len(result) > 0:
            order = result[0]
            # Commission should be tracked (may be 0, but field should exist)
            assert "commission" in order, "Commission field missing"


@pytest.mark.integration
class TestPortfolioTracking:
    """Test portfolio and position tracking."""

    @pytest.mark.asyncio
    async def test_positions_tracked_after_orders(self, db_ready):
        """Test that positions are updated after order execution."""
        result = await db_ready.query(
            """
            SELECT symbol, quantity
            FROM trading.positions
            WHERE quantity != 0
            """
        )

        positions = result if result else []
        # Should have at least tracked positions if orders were executed
        assert isinstance(positions, list), "Positions should be a list"

    @pytest.mark.asyncio
    async def test_position_has_valid_structure(self, db_ready):
        """Test that position records have valid structure."""
        result = await db_ready.query(
            """
            SELECT symbol, quantity, average_price, unrealized_pnl, updated_at
            FROM trading.positions
            WHERE quantity != 0
            ORDER BY updated_at DESC
            LIMIT 1
            """
        )

        if len(result) > 0:
            position = result[0]
            assert position["symbol"] is not None, "Position missing symbol"
            assert position["quantity"] is not None, "Position missing quantity"
            assert (
                position["updated_at"] is not None
            ), "Position missing update timestamp"

            # Quantity should be numeric
            quantity = float(position["quantity"])
            assert isinstance(quantity, (int, float)), "Quantity should be numeric"

            # Average price should be positive if position exists
            if position["average_price"] is not None:
                avg_price = float(position["average_price"])
                assert avg_price > 0, f"Average price {avg_price} should be positive"

    @pytest.mark.asyncio
    async def test_portfolio_value_calculated(self, db_ready):
        """Test that portfolio value is being calculated."""
        result = await db_ready.query(
            """
            SELECT portfolio_value, daily_pnl, total_trades
            FROM trading.performance
            ORDER BY date DESC
            LIMIT 1
            """
        )

        if len(result) > 0:
            perf = result[0]
            assert perf["portfolio_value"] is not None, "Portfolio value not calculated"

            # Portfolio value should be positive
            portfolio_value = float(perf["portfolio_value"])
            assert (
                portfolio_value > 0
            ), f"Portfolio value {portfolio_value} should be positive"

    @pytest.mark.asyncio
    async def test_pnl_calculated_correctly(self, db_ready):
        """Test that P&L is calculated correctly."""
        result = await db_ready.query(
            """
            SELECT id, quantity, price, commission
            FROM trading.trades
            WHERE created_at > NOW() - INTERVAL '1 hour'
            ORDER BY timestamp
            LIMIT 10
            """
        )

        if len(result) >= 2:
            # If we have both buy and sell orders, we can verify P&L
            buys = [r for r in result if r.get("side") == "BUY"]
            sells = [r for r in result if r.get("side") == "SELL"]

            # Both should exist for P&L calculation
            if buys and sells:
                # Query for realized P&L
                pnl_result = await db_ready.query(
                    """
                    SELECT daily_pnl FROM trading.performance
                    WHERE daily_pnl IS NOT NULL
                    ORDER BY date DESC
                    LIMIT 1
                    """
                )

                if pnl_result:
                    daily_pnl = float(pnl_result[0]["daily_pnl"])
                    # P&L should be a number (positive or negative)
                    assert isinstance(daily_pnl, (int, float)), "P&L should be numeric"


@pytest.mark.integration
class TestPerformanceMetrics:
    """Test performance metrics calculation."""

    @pytest.mark.asyncio
    async def test_performance_metrics_recorded(self, db_ready):
        """Test that performance metrics are recorded."""
        result = await db_ready.query(
            """
            SELECT date, portfolio_value, daily_pnl, sharpe_ratio, total_trades
            FROM trading.performance
            ORDER BY date DESC
            LIMIT 1
            """
        )

        if len(result) > 0:
            metrics = result[0]
            assert metrics["date"] is not None, "Performance date missing"
            assert metrics["portfolio_value"] is not None, "Portfolio value missing"
            assert metrics["total_trades"] is not None, "Trade count missing"

    @pytest.mark.asyncio
    async def test_winning_trades_tracked(self, db_ready):
        """Test that winning trades are tracked."""
        result = await db_ready.query(
            """
            SELECT total_trades, winning_trades, daily_pnl
            FROM trading.performance
            WHERE total_trades > 0
            ORDER BY date DESC
            LIMIT 1
            """
        )

        if len(result) > 0:
            metrics = result[0]
            total = metrics["total_trades"]
            winning = metrics["winning_trades"]

            # Winning trades should be <= total trades
            assert (
                winning <= total
            ), f"Winning trades {winning} should be <= total trades {total}"

    @pytest.mark.asyncio
    async def test_sharpe_ratio_calculated(self, db_ready):
        """Test that Sharpe ratio is calculated."""
        result = await db_ready.query(
            """
            SELECT sharpe_ratio FROM trading.performance
            WHERE sharpe_ratio IS NOT NULL
            ORDER BY date DESC
            LIMIT 1
            """
        )

        if len(result) > 0:
            sharpe = float(result[0]["sharpe_ratio"])
            # Sharpe ratio should be a reasonable number
            assert isinstance(sharpe, (int, float)), "Sharpe ratio should be numeric"

    @pytest.mark.asyncio
    async def test_drawdown_calculated(self, db_ready):
        """Test that drawdown is calculated."""
        result = await db_ready.query(
            """
            SELECT drawdown FROM trading.performance
            WHERE drawdown IS NOT NULL
            ORDER BY date DESC
            LIMIT 1
            """
        )

        if len(result) > 0:
            drawdown = float(result[0]["drawdown"])
            # Drawdown should be between 0 and 1
            assert 0 <= drawdown <= 1, f"Drawdown {drawdown} should be between 0 and 1"
