"""Unit tests for backtest engine module.

Tests cover:
- BacktestConfig validation
- Tick data loading and processing
- Order simulation (entry/exit)
- Portfolio tracking
- Trade lifecycle

Per docs/design.md §3.3 (Testing Strategy)
and methodology.md §7 (Test Coverage).
"""

from datetime import datetime

import pytest

from src.backtest.backtest_engine import (
    BacktestConfig,
    BacktestEngine,
    BacktestSnapshot,
    SimulatedTrade,
    Tick,
)


class TestBacktestConfig:
    """Test BacktestConfig validation."""

    def test_valid_config(self):
        """Test creation of valid config."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            initial_balance=10000.0,
            position_size_pct=0.5,
            fees_pct=0.001,
            slippage_pct=0.0005,
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        config.validate()  # Should not raise

    def test_invalid_pair(self):
        """Test validation of pair tuple."""
        config = BacktestConfig(
            pair=("BTCUSDT",),  # Only one symbol
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            strategy_params={},
        )

        with pytest.raises(ValueError, match="pair must be a tuple of 2"):
            config.validate()

    def test_invalid_initial_balance(self):
        """Test validation of initial balance."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            initial_balance=-1000.0,  # Negative
            strategy_params={},
        )

        with pytest.raises(ValueError, match="initial_balance must be positive"):
            config.validate()

    def test_invalid_position_size_pct(self):
        """Test validation of position size percentage."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            position_size_pct=1.5,  # > 1.0
            strategy_params={},
        )

        with pytest.raises(ValueError, match="position_size_pct must be between"):
            config.validate()

    def test_invalid_fees_pct(self):
        """Test validation of fees percentage."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            fees_pct=0.05,  # > 1%
            strategy_params={},
        )

        with pytest.raises(ValueError, match="fees_pct must be between"):
            config.validate()

    def test_invalid_date_range(self):
        """Test validation of date range."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 12, 31),
            end_date=datetime(2025, 1, 1),  # end before start
            strategy_params={},
        )

        with pytest.raises(ValueError, match="start_date must be before end_date"):
            config.validate()

    def test_invalid_strategy_params(self):
        """Test validation of strategy parameters."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            strategy_params={},  # Empty
        )

        with pytest.raises(ValueError, match="strategy_params must not be empty"):
            config.validate()


class TestTick:
    """Test Tick data class."""

    def test_tick_creation(self):
        """Test Tick creation."""
        tick = Tick(
            symbol="BTCUSDT",
            timestamp=datetime(2025, 1, 1, 12, 0, 0),
            close=50000.0,
            open=49900.0,
            high=50100.0,
            low=49900.0,
            volume=100.0,
        )

        assert tick.symbol == "BTCUSDT"
        assert tick.close == 50000.0
        assert tick.volume == 100.0

    def test_tick_from_db_row(self):
        """Test creating Tick from database row."""
        row = {
            "symbol": "ETHUSDT",
            "timestamp": datetime(2025, 1, 1, 12, 0, 0),
            "open": 3000.0,
            "high": 3100.0,
            "low": 2900.0,
            "close": 3050.0,
            "volume": 500.0,
            "bid": 3048.0,
            "ask": 3052.0,
        }

        tick = Tick.from_db_row(row)

        assert tick.symbol == "ETHUSDT"
        assert tick.close == 3050.0
        assert tick.bid == 3048.0
        assert tick.ask == 3052.0

    def test_tick_from_db_row_missing_bid_ask(self):
        """Test Tick creation from row without bid/ask."""
        row = {
            "symbol": "BTCUSDT",
            "timestamp": datetime(2025, 1, 1, 12, 0, 0),
            "open": 50000.0,
            "high": 50100.0,
            "low": 49900.0,
            "close": 50000.0,
            "volume": 100.0,
        }

        tick = Tick.from_db_row(row)

        assert tick.bid == 0.0
        assert tick.ask == 0.0


class TestSimulatedTrade:
    """Test SimulatedTrade data class."""

    def test_trade_creation(self):
        """Test SimulatedTrade creation."""
        trade = SimulatedTrade(
            symbol="BTCUSDT",
            side="BUY",
            entry_price=50000.0,
            entry_quantity=1.0,
            timestamp=datetime(2025, 1, 1, 12, 0, 0),
        )

        assert trade.symbol == "BTCUSDT"
        assert trade.side == "BUY"
        assert trade.status == "OPEN"
        assert trade.exit_price is None
        assert trade.realized_pnl is None

    def test_trade_closure(self):
        """Test closing a trade."""
        trade = SimulatedTrade(
            symbol="BTCUSDT",
            side="BUY",
            entry_price=50000.0,
            entry_quantity=1.0,
        )

        # Simulate closing
        trade.exit_price = 51000.0
        trade.commission = 51.0
        trade.realized_pnl = 1000.0 - 51.0
        trade.status = "CLOSED"
        trade.exit_time = datetime.utcnow()

        assert trade.status == "CLOSED"
        assert trade.realized_pnl == 949.0


class TestBacktestSnapshot:
    """Test BacktestSnapshot data class."""

    def test_snapshot_creation(self):
        """Test BacktestSnapshot creation."""
        snapshot = BacktestSnapshot(
            timestamp=datetime(2025, 1, 1, 12, 0, 0),
            cash_balance=5000.0,
            equity_value=5000.0,
            total_portfolio_value=10000.0,
        )

        assert snapshot.cash_balance == 5000.0
        assert snapshot.total_portfolio_value == 10000.0
        assert len(snapshot.open_trades) == 0

    def test_snapshot_with_open_trades(self):
        """Test snapshot with open positions."""
        trade = SimulatedTrade(
            symbol="BTCUSDT",
            side="BUY",
            entry_price=50000.0,
            entry_quantity=1.0,
        )

        snapshot = BacktestSnapshot(
            timestamp=datetime(2025, 1, 1, 12, 0, 0),
            cash_balance=0.0,
            equity_value=50000.0,
            total_portfolio_value=50000.0,
            open_trades={trade.trade_id: trade},
        )

        assert len(snapshot.open_trades) == 1
        assert list(snapshot.open_trades.values())[0].symbol == "BTCUSDT"


class TestBacktestEngine:
    """Test BacktestEngine."""

    def test_engine_initialization(self):
        """Test engine initialization."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        engine = BacktestEngine(config)

        assert engine.config == config
        assert engine.trades == []
        assert engine.snapshots == []
        assert engine.current_snapshot is None

    def test_position_size_calculation(self):
        """Test position size calculation."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            initial_balance=10000.0,
            position_size_pct=0.5,
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        engine = BacktestEngine(config)

        # With 10000 balance, 50% allocation per leg:
        # Each leg gets: 10000 * 0.5 / 2 = 2500
        # At 50000 price: qty = 2500 / 50000 = 0.05
        qty = engine._calculate_position_size(10000.0, 50000.0)

        assert qty == pytest.approx(0.05, rel=1e-6)

    def test_position_size_with_insufficient_balance(self):
        """Test position size with zero balance."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        engine = BacktestEngine(config)

        qty = engine._calculate_position_size(0.0, 50000.0)

        assert qty == 0.0

    def test_snapshot_decision(self):
        """Test snapshot decision logic."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        engine = BacktestEngine(config)

        # First tick should always snapshot
        tick1 = Tick(
            symbol="BTCUSDT",
            timestamp=datetime(2025, 1, 1, 12, 0, 0),
            close=50000.0,
            open=50000.0,
            high=50000.0,
            low=50000.0,
            volume=100.0,
        )

        assert engine._should_snapshot(tick1) is True

        # Update last snapshot time
        engine._last_snapshot_time = datetime(2025, 1, 1, 12, 0, 0)

        # Tick 5 minutes later should not snapshot
        tick2 = Tick(
            symbol="BTCUSDT",
            timestamp=datetime(2025, 1, 1, 12, 5, 0),
            close=50000.0,
            open=50000.0,
            high=50000.0,
            low=50000.0,
            volume=100.0,
        )

        assert engine._should_snapshot(tick2) is False

        # Tick 1 hour later should snapshot
        tick3 = Tick(
            symbol="BTCUSDT",
            timestamp=datetime(2025, 1, 1, 13, 0, 0),
            close=50000.0,
            open=50000.0,
            high=50000.0,
            low=50000.0,
            volume=100.0,
        )

        assert engine._should_snapshot(tick3) is True


class TestBacktestReport:
    """Test BacktestReport calculations."""

    def test_report_creation(self):
        """Test BacktestReport creation."""
        from src.backtest.backtest_engine import BacktestReport

        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            initial_balance=10000.0,
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        report = BacktestReport(
            config=config,
            trades=[],
            snapshots=[],
            initial_balance=10000.0,
            execution_duration_seconds=10.0,
        )

        assert report.initial_balance == 10000.0
        assert report.execution_duration_seconds == 10.0

    def test_report_final_balance(self):
        """Test final balance calculation."""
        from src.backtest.backtest_engine import BacktestReport

        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            initial_balance=10000.0,
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        snapshot = BacktestSnapshot(
            timestamp=datetime(2025, 12, 31),
            cash_balance=5000.0,
            equity_value=6000.0,
            total_portfolio_value=11000.0,
        )

        report = BacktestReport(
            config=config,
            trades=[],
            snapshots=[snapshot],
            initial_balance=10000.0,
            execution_duration_seconds=10.0,
        )

        assert report.final_balance == 11000.0

    def test_report_total_return(self):
        """Test total return calculation."""
        from src.backtest.backtest_engine import BacktestReport

        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            initial_balance=10000.0,
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        snapshot = BacktestSnapshot(
            timestamp=datetime(2025, 12, 31),
            cash_balance=5000.0,
            equity_value=6000.0,
            total_portfolio_value=11000.0,
        )

        report = BacktestReport(
            config=config,
            trades=[],
            snapshots=[snapshot],
            initial_balance=10000.0,
            execution_duration_seconds=10.0,
        )

        assert report.total_return == pytest.approx(0.10, rel=1e-3)  # 10% return

    def test_report_win_rate(self):
        """Test win rate calculation."""
        from src.backtest.backtest_engine import BacktestReport

        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            initial_balance=10000.0,
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        # 3 winning trades, 2 losing trades
        trades = [
            SimulatedTrade(realized_pnl=100.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=50.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-30.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=75.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-25.0, status="CLOSED"),
        ]

        report = BacktestReport(
            config=config,
            trades=trades,
            snapshots=[],
            initial_balance=10000.0,
            execution_duration_seconds=10.0,
        )

        assert report.total_trades == 5
        assert report.winning_trades == 3
        assert report.losing_trades == 2
        assert report.win_rate == pytest.approx(0.6, rel=1e-6)  # 60%

    def test_report_profit_factor(self):
        """Test profit factor calculation."""
        from src.backtest.backtest_engine import BacktestReport

        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            initial_balance=10000.0,
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        trades = [
            SimulatedTrade(realized_pnl=100.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=50.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-20.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-10.0, status="CLOSED"),
        ]

        report = BacktestReport(
            config=config,
            trades=trades,
            snapshots=[],
            initial_balance=10000.0,
            execution_duration_seconds=10.0,
        )

        # Gross profit: 100 + 50 = 150
        # Gross loss: 20 + 10 = 30
        # Profit factor: 150 / 30 = 5.0
        assert report.profit_factor == pytest.approx(5.0, rel=1e-6)

    def test_report_summary(self):
        """Test summary generation."""
        from src.backtest.backtest_engine import BacktestReport

        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            initial_balance=10000.0,
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        snapshot = BacktestSnapshot(
            timestamp=datetime(2025, 12, 31),
            cash_balance=5000.0,
            equity_value=6000.0,
            total_portfolio_value=11000.0,
        )

        report = BacktestReport(
            config=config,
            trades=[],
            snapshots=[snapshot],
            initial_balance=10000.0,
            execution_duration_seconds=10.0,
        )

        summary = report.summary()

        assert "BTCUSDT" in summary
        assert "ETHUSDT" in summary
        # Just verify key metrics are present in some form
        assert (
            "Total Return" in summary
            or "total_return" in summary
            or "Final Balance" in summary
        )
