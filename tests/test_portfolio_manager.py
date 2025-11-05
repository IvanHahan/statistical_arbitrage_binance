"""Unit tests for portfolio management system.

Test coverage:
- Position tracking (opening, closing)
- P&L calculation (realized, unrealized)
- Performance metrics (Sharpe, drawdown, win rate)
- Portfolio metrics and reconciliation
- Edge cases (zero balance, loss scenarios, metric boundaries)
"""

from datetime import datetime, timedelta

import pytest

from src.portfolio.portfolio_manager import (
    ClosedTrade,
    PerformanceMetrics,
    PortfolioManager,
    Position,
)


class TestPosition:
    """Test Position dataclass."""

    def test_position_creation(self):
        """Test creating a position."""
        pos = Position(
            symbol="BTCUSDT",
            quantity=1.0,
            entry_price=50000.0,
            side="BUY",
        )

        assert pos.symbol == "BTCUSDT"
        assert pos.quantity == 1.0
        assert pos.entry_price == 50000.0
        assert pos.side == "BUY"

    def test_unrealized_pnl_long_profit(self):
        """Test unrealized P&L on profitable long position."""
        pos = Position(
            symbol="BTCUSDT",
            quantity=1.0,
            entry_price=50000.0,
            side="BUY",
        )

        pnl = pos.unrealized_pnl_at(51000.0)
        assert pnl == 1000.0  # 1 * (51000 - 50000)

    def test_unrealized_pnl_long_loss(self):
        """Test unrealized P&L on losing long position."""
        pos = Position(
            symbol="BTCUSDT",
            quantity=1.0,
            entry_price=50000.0,
            side="BUY",
        )

        pnl = pos.unrealized_pnl_at(49000.0)
        assert pnl == -1000.0  # 1 * (49000 - 50000)

    def test_unrealized_pnl_short_profit(self):
        """Test unrealized P&L on profitable short position."""
        pos = Position(
            symbol="ETHUSDT",
            quantity=10.0,
            entry_price=3000.0,
            side="SELL",
        )

        pnl = pos.unrealized_pnl_at(2900.0)
        assert pnl == 1000.0  # 10 * (3000 - 2900)

    def test_unrealized_pnl_short_loss(self):
        """Test unrealized P&L on losing short position."""
        pos = Position(
            symbol="ETHUSDT",
            quantity=10.0,
            entry_price=3000.0,
            side="SELL",
        )

        pnl = pos.unrealized_pnl_at(3100.0)
        assert pnl == -1000.0  # 10 * (3000 - 3100)


class TestClosedTrade:
    """Test ClosedTrade dataclass."""

    def test_closed_trade_creation(self):
        """Test creating a closed trade."""
        entry_time = datetime.utcnow()
        exit_time = datetime.utcnow()

        trade = ClosedTrade(
            symbol="BTCUSDT",
            side="BUY",
            entry_price=50000.0,
            exit_price=51000.0,
            quantity=1.0,
            entry_time=entry_time,
            exit_time=exit_time,
            commission=10.0,
        )

        assert trade.symbol == "BTCUSDT"
        assert trade.quantity == 1.0

    def test_realized_pnl_winning_trade(self):
        """Test realized P&L for winning trade."""
        trade = ClosedTrade(
            symbol="BTCUSDT",
            side="BUY",
            entry_price=50000.0,
            exit_price=51000.0,
            quantity=1.0,
            entry_time=datetime.utcnow(),
            exit_time=datetime.utcnow(),
            commission=10.0,
        )

        pnl = trade.realized_pnl
        assert pnl == 990.0  # 1 * (51000 - 50000) - 10

    def test_realized_pnl_losing_trade(self):
        """Test realized P&L for losing trade."""
        trade = ClosedTrade(
            symbol="BTCUSDT",
            side="BUY",
            entry_price=50000.0,
            exit_price=49500.0,
            quantity=1.0,
            entry_time=datetime.utcnow(),
            exit_time=datetime.utcnow(),
            commission=10.0,
        )

        pnl = trade.realized_pnl
        assert pnl == -510.0  # 1 * (49500 - 50000) - 10

    def test_is_winning_trade_true(self):
        """Test is_winning_trade property for winning trade."""
        trade = ClosedTrade(
            symbol="BTCUSDT",
            side="BUY",
            entry_price=50000.0,
            exit_price=51000.0,
            quantity=1.0,
            entry_time=datetime.utcnow(),
            exit_time=datetime.utcnow(),
            commission=0.0,
        )

        assert trade.is_winning_trade is True

    def test_is_winning_trade_false(self):
        """Test is_winning_trade property for losing trade."""
        trade = ClosedTrade(
            symbol="BTCUSDT",
            side="BUY",
            entry_price=50000.0,
            exit_price=49000.0,
            quantity=1.0,
            entry_time=datetime.utcnow(),
            exit_time=datetime.utcnow(),
            commission=0.0,
        )

        assert trade.is_winning_trade is False


class TestPerformanceMetrics:
    """Test PerformanceMetrics calculation."""

    def test_performance_from_empty_trades(self):
        """Test metrics calculation with no trades."""
        metrics = PerformanceMetrics.from_trades([])

        assert metrics.total_trades == 0
        assert metrics.winning_trades == 0
        assert metrics.win_rate == 0.0
        assert metrics.sharpe_ratio == 0.0
        assert metrics.profit_factor == 0.0

    def test_performance_from_single_winning_trade(self):
        """Test metrics from single winning trade."""
        trade = ClosedTrade(
            symbol="BTCUSDT",
            side="BUY",
            entry_price=50000.0,
            exit_price=51000.0,
            quantity=1.0,
            entry_time=datetime.utcnow(),
            exit_time=datetime.utcnow(),
            commission=0.0,
        )

        metrics = PerformanceMetrics.from_trades([trade])

        assert metrics.total_trades == 1
        assert metrics.winning_trades == 1
        assert metrics.losing_trades == 0
        assert metrics.win_rate == 1.0
        assert metrics.avg_win == 1000.0
        assert metrics.avg_loss == 0.0

    def test_performance_mixed_trades(self):
        """Test metrics with mixed winning/losing trades."""
        trades = [
            ClosedTrade(
                symbol="BTCUSDT",
                side="BUY",
                entry_price=50000.0,
                exit_price=51000.0,
                quantity=1.0,
                entry_time=datetime.utcnow(),
                exit_time=datetime.utcnow(),
                commission=0.0,
            ),
            ClosedTrade(
                symbol="ETHUSDT",
                side="BUY",
                entry_price=3000.0,
                exit_price=2900.0,
                quantity=1.0,
                entry_time=datetime.utcnow(),
                exit_time=datetime.utcnow(),
                commission=0.0,
            ),
        ]

        metrics = PerformanceMetrics.from_trades(trades)

        assert metrics.total_trades == 2
        assert metrics.winning_trades == 1
        assert metrics.losing_trades == 1
        assert metrics.win_rate == 0.5
        assert metrics.avg_win == 1000.0
        assert metrics.avg_loss == 100.0
        assert metrics.profit_factor == 10.0

    def test_performance_with_daily_returns(self):
        """Test Sharpe ratio calculation with daily returns."""
        daily_returns = [0.01, 0.02, -0.01, 0.03, 0.00]  # 1%, 2%, -1%, 3%, 0%

        trades = [
            ClosedTrade(
                symbol="BTCUSDT",
                side="BUY",
                entry_price=50000.0 * (1 + ret),
                exit_price=50000.0 * (1 + ret),
                quantity=1.0,
                entry_time=datetime.utcnow() - timedelta(days=i),
                exit_time=datetime.utcnow() - timedelta(days=i),
                commission=0.0,
            )
            for i, ret in enumerate(daily_returns)
        ]

        metrics = PerformanceMetrics.from_trades(trades, daily_returns=daily_returns)

        # Sharpe should be calculated and annualized
        assert metrics.sharpe_ratio != 0.0
        assert metrics.daily_returns == daily_returns


class TestPortfolioManager:
    """Test PortfolioManager functionality."""

    def test_portfolio_initialization(self):
        """Test initializing portfolio manager."""
        pm = PortfolioManager(initial_balance=100000.0)

        assert pm.initial_balance == 100000.0
        assert pm.current_balance == 100000.0
        assert len(pm.open_positions) == 0
        assert len(pm.closed_trades) == 0
        assert pm.realized_pnl == 0.0

    @pytest.mark.asyncio
    async def test_record_long_trade_open(self):
        """Test recording a BUY order to open long position."""
        pm = PortfolioManager(initial_balance=100000.0)

        success = await pm.record_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=1.0,
            price=50000.0,
            commission=10.0,
        )

        assert success is True
        assert "BTCUSDT" in pm.open_positions
        position = pm.open_positions["BTCUSDT"]
        assert position.quantity == 1.0
        assert position.entry_price == 50000.0
        assert position.side == "BUY"
        assert len(pm.closed_trades) == 0

    @pytest.mark.asyncio
    async def test_record_long_trade_close_profit(self):
        """Test closing a long position with profit."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Open position
        await pm.record_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=1.0,
            price=50000.0,
            commission=0.0,
        )

        # Close position with profit
        initial_balance = pm.current_balance
        await pm.record_trade(
            symbol="BTCUSDT",
            side="SELL",
            quantity=1.0,
            price=51000.0,
            commission=0.0,
        )

        assert "BTCUSDT" not in pm.open_positions
        assert len(pm.closed_trades) == 1
        assert pm.realized_pnl == 1000.0
        assert pm.current_balance == initial_balance + 1000.0

    @pytest.mark.asyncio
    async def test_record_long_trade_close_loss(self):
        """Test closing a long position with loss."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Open position
        await pm.record_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=1.0,
            price=50000.0,
            commission=0.0,
        )

        # Close position with loss
        await pm.record_trade(
            symbol="BTCUSDT",
            side="SELL",
            quantity=1.0,
            price=49000.0,
            commission=0.0,
        )

        assert "BTCUSDT" not in pm.open_positions
        assert len(pm.closed_trades) == 1
        assert pm.realized_pnl == -1000.0
        assert pm.daily_loss == 1000.0

    @pytest.mark.asyncio
    async def test_record_short_trade_open(self):
        """Test opening a SHORT position."""
        pm = PortfolioManager(initial_balance=100000.0)

        success = await pm.record_trade(
            symbol="ETHUSDT",
            side="SELL",
            quantity=10.0,
            price=3000.0,
            commission=0.0,
        )

        assert success is True
        assert "ETHUSDT" in pm.open_positions
        position = pm.open_positions["ETHUSDT"]
        assert position.quantity == 10.0
        assert position.entry_price == 3000.0
        assert position.side == "SELL"

    @pytest.mark.asyncio
    async def test_record_short_trade_close_profit(self):
        """Test closing a short position with profit."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Open short
        await pm.record_trade(
            symbol="ETHUSDT",
            side="SELL",
            quantity=10.0,
            price=3000.0,
            commission=0.0,
        )

        initial_balance = pm.current_balance

        # Close short with profit
        await pm.record_trade(
            symbol="ETHUSDT",
            side="BUY",
            quantity=10.0,
            price=2900.0,
            commission=0.0,
        )

        assert "ETHUSDT" not in pm.open_positions
        assert len(pm.closed_trades) == 1
        # For short: entry=3000, exit=2900, qty=10 -> profit=10*(3000-2900)=1000
        assert pm.realized_pnl == 1000.0

    @pytest.mark.asyncio
    async def test_multiple_positions(self):
        """Test tracking multiple open positions."""
        pm = PortfolioManager(initial_balance=100000.0)

        await pm.record_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=1.0,
            price=50000.0,
            commission=0.0,
        )

        await pm.record_trade(
            symbol="ETHUSDT",
            side="BUY",
            quantity=10.0,
            price=3000.0,
            commission=0.0,
        )

        assert len(pm.open_positions) == 2
        assert "BTCUSDT" in pm.open_positions
        assert "ETHUSDT" in pm.open_positions

    def test_get_unrealized_pnl_no_prices(self):
        """Test unrealized P&L with no prices provided."""
        pm = PortfolioManager(initial_balance=100000.0)
        pnl = pm.get_unrealized_pnl(current_prices=None)
        assert pnl == 0.0

    @pytest.mark.asyncio
    async def test_get_unrealized_pnl_single_position(self):
        """Test unrealized P&L calculation."""
        pm = PortfolioManager(initial_balance=100000.0)

        await pm.record_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=1.0,
            price=50000.0,
            commission=0.0,
        )

        pnl = pm.get_unrealized_pnl(current_prices={"BTCUSDT": 51000.0})
        assert pnl == 1000.0

    @pytest.mark.asyncio
    async def test_get_unrealized_pnl_multiple_positions(self):
        """Test unrealized P&L with multiple positions."""
        pm = PortfolioManager(initial_balance=100000.0)

        await pm.record_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=1.0,
            price=50000.0,
            commission=0.0,
        )

        await pm.record_trade(
            symbol="ETHUSDT",
            side="BUY",
            quantity=10.0,
            price=3000.0,
            commission=0.0,
        )

        pnl = pm.get_unrealized_pnl(
            current_prices={"BTCUSDT": 51000.0, "ETHUSDT": 2900.0}
        )
        assert pnl == 1000.0 - 1000.0  # BTC profit, ETH loss = 0

    def test_get_portfolio_metrics_empty(self):
        """Test portfolio metrics with no positions."""
        pm = PortfolioManager(initial_balance=100000.0)

        metrics = pm.get_portfolio_metrics(current_prices={})

        assert metrics.total_balance == 100000.0
        assert metrics.unrealized_pnl == 0.0
        assert metrics.realized_pnl == 0.0
        assert metrics.total_pnl == 0.0
        assert metrics.num_open_positions == 0

    @pytest.mark.asyncio
    async def test_get_portfolio_metrics_with_positions(self):
        """Test portfolio metrics with open positions."""
        pm = PortfolioManager(initial_balance=100000.0)

        await pm.record_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=1.0,
            price=50000.0,
            commission=0.0,
        )

        metrics = pm.get_portfolio_metrics(current_prices={"BTCUSDT": 51000.0})

        assert metrics.num_open_positions == 1
        assert metrics.unrealized_pnl == 1000.0
        assert metrics.total_pnl == 1000.0

    def test_get_performance_metrics_no_trades(self):
        """Test performance metrics with no trades."""
        pm = PortfolioManager(initial_balance=100000.0)

        perf = pm.get_performance_metrics(period_days=1)

        assert perf.total_trades == 0
        assert perf.winning_trades == 0
        assert perf.win_rate == 0.0

    @pytest.mark.asyncio
    async def test_get_performance_metrics_period_trades(self):
        """Test performance metrics for specific period."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Add a trade from today
        await pm.record_trade("BTCUSDT", "BUY", 1.0, 50000.0)
        await pm.record_trade("BTCUSDT", "SELL", 1.0, 51000.0)

        perf = pm.get_performance_metrics(period_days=1)

        assert perf.total_trades == 1
        assert perf.winning_trades == 1
        assert perf.win_rate == 1.0

    def test_reset_daily_metrics(self):
        """Test resetting daily metrics."""
        pm = PortfolioManager(initial_balance=100000.0)
        pm.daily_loss = 5000.0
        pm.daily_trades = ["trade1"]

        pm.reset_daily_metrics()

        assert pm.daily_loss == 0.0
        assert pm.daily_trades == []
        assert pm.daily_returns == []

    def test_get_position_summary_empty(self):
        """Test position summary with no positions."""
        pm = PortfolioManager(initial_balance=100000.0)

        summary = pm.get_position_summary()

        assert summary == {}

    @pytest.mark.asyncio
    async def test_get_position_summary_with_positions(self):
        """Test position summary."""
        pm = PortfolioManager(initial_balance=100000.0)

        await pm.record_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=1.0,
            price=50000.0,
            commission=0.0,
        )

        summary = pm.get_position_summary()

        assert "BTCUSDT" in summary
        assert summary["BTCUSDT"]["symbol"] == "BTCUSDT"
        assert summary["BTCUSDT"]["quantity"] == 1.0
        assert summary["BTCUSDT"]["entry_price"] == 50000.0

    def test_get_trade_history_empty(self):
        """Test trade history with no trades."""
        pm = PortfolioManager(initial_balance=100000.0)

        history = pm.get_trade_history(limit=100)

        assert history == []

    @pytest.mark.asyncio
    async def test_get_trade_history(self):
        """Test retrieving trade history."""
        pm = PortfolioManager(initial_balance=100000.0)

        await pm.record_trade("BTCUSDT", "BUY", 1.0, 50000.0)
        await pm.record_trade("BTCUSDT", "SELL", 1.0, 51000.0)

        history = pm.get_trade_history(limit=100)

        assert len(history) == 1
        assert history[0]["symbol"] == "BTCUSDT"
        assert history[0]["realized_pnl"] == 1000.0

    @pytest.mark.asyncio
    async def test_cache_metrics_no_redis(self):
        """Test cache metrics with no Redis client."""
        pm = PortfolioManager(initial_balance=100000.0, redis_client=None)

        result = await pm.cache_metrics()

        assert result is False

    @pytest.mark.asyncio
    async def test_persist_snapshot_no_db(self):
        """Test persist snapshot with no database."""
        pm = PortfolioManager(initial_balance=100000.0, db_pool=None)

        result = await pm.persist_snapshot()

        assert result is False


class TestPortfolioEdgeCases:
    """Test edge cases and error conditions."""

    def test_zero_balance(self):
        """Test portfolio with zero balance."""
        pm = PortfolioManager(initial_balance=0.0)

        metrics = pm.get_portfolio_metrics()
        assert metrics.total_balance == 0.0
        assert metrics.portfolio_return == 0.0  # Should not crash

    def test_negative_prices(self):
        """Test handling of invalid (negative) prices."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Should handle gracefully without crashing
        pnl = pm.get_unrealized_pnl(
            current_prices={"BTCUSDT": -1000.0}  # Invalid price
        )
        # Calculation still works, but result is nonsensical
        assert isinstance(pnl, (int, float))

    @pytest.mark.asyncio
    async def test_duplicate_position_open(self):
        """Test opening a position when one already exists."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Open first position
        await pm.record_trade("BTCUSDT", "BUY", 1.0, 50000.0)
        # Open second position (should replace)
        await pm.record_trade("BTCUSDT", "BUY", 2.0, 51000.0)

        # Should have only one position (the new one)
        assert len(pm.open_positions) == 1

    @pytest.mark.asyncio
    async def test_close_nonexistent_position(self):
        """Test closing a position that doesn't exist."""
        pm = PortfolioManager(initial_balance=100000.0)

        # Try to sell without buying first
        success = await pm.record_trade(
            symbol="BTCUSDT",
            side="SELL",
            quantity=1.0,
            price=50000.0,
        )

        # Should succeed (opens short), not fail
        assert success is True
        assert "BTCUSDT" in pm.open_positions

    def test_very_large_numbers(self):
        """Test handling of very large portfolio values."""
        pm = PortfolioManager(initial_balance=1e9)  # $1 billion

        metrics = pm.get_portfolio_metrics()
        assert metrics.total_balance == 1e9
        assert metrics.portfolio_return == 0.0

    @pytest.mark.asyncio
    async def test_very_small_position(self):
        """Test handling of very small position sizes."""
        pm = PortfolioManager(initial_balance=100000.0)

        success = await pm.record_trade(
            symbol="BTCUSDT",
            side="BUY",
            quantity=0.00001,  # 0.00001 BTC
            price=50000.0,
        )

        assert success is True
        assert pm.open_positions["BTCUSDT"].quantity == 0.00001

    @pytest.mark.asyncio
    async def test_commission_impact_on_pnl(self):
        """Test that commission correctly impacts P&L."""
        pm = PortfolioManager(initial_balance=100000.0)

        await pm.record_trade("BTCUSDT", "BUY", 1.0, 50000.0, commission=0.0)
        await pm.record_trade("BTCUSDT", "SELL", 1.0, 51000.0, commission=50.0)

        assert pm.realized_pnl == 950.0  # 1000 gain - 50 commission
