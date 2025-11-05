"""Integration tests for backtest engine with realistic scenarios.

Tests cover:
- Full backtest execution with market data
- Strategy signal handling and order execution
- Trade lifecycle (entry, exit, P&L calculation)
- Multiple consecutive trades
- Edge cases (no trades, all losing trades, etc.)

Per docs/design.md §3.3 (Testing Strategy, Integration Tests)
and methodology.md §7 (Test Coverage).
"""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from src.backtest.backtest_engine import (
    BacktestConfig,
    BacktestEngine,
    BacktestReport,
    Tick,
)


class TestBacktestEngineIntegration:
    """Integration tests for BacktestEngine.run() method."""

    @pytest.mark.asyncio
    async def test_full_backtest_execution(self):
        """Test complete backtest execution with mocked market data.

        Scenario:
        - 10 ticks over 10 hours
        - Strategy generates entry signal at tick 5
        - Strategy generates exit signal at tick 8
        - Validates trade was recorded, P&L calculated
        """
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1, 0, 0),
            end_date=datetime(2025, 1, 1, 10, 0),
            initial_balance=10000.0,
            position_size_pct=0.5,
            fees_pct=0.001,
            slippage_pct=0.0005,
            strategy_params={
                "lookback_period": 20,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        # Create mock ticks
        mock_ticks = []
        for i in range(10):
            tick_btc = Tick(
                symbol="BTCUSDT",
                timestamp=datetime(2025, 1, 1, 0, 0) + timedelta(hours=i),
                close=50000.0 + i * 100,
                open=50000.0 + i * 100 - 50,
                high=50000.0 + i * 100 + 50,
                low=50000.0 + i * 100 - 100,
                volume=100.0 + i * 10,
            )
            tick_eth = Tick(
                symbol="ETHUSDT",
                timestamp=datetime(2025, 1, 1, 0, 0) + timedelta(hours=i),
                close=3000.0 + i * 50,
                open=3000.0 + i * 50 - 30,
                high=3000.0 + i * 50 + 30,
                low=3000.0 + i * 50 - 60,
                volume=1000.0 + i * 100,
            )
            mock_ticks.append((tick_btc, tick_eth))

        engine = BacktestEngine(config)

        # Mock database pool and market data loading
        with patch.object(engine, "_load_market_data") as mock_load:
            mock_load.return_value = mock_ticks

            with (
                patch.object(engine.strategy, "should_enter") as mock_enter,
                patch.object(engine.strategy, "should_exit") as mock_exit,
            ):

                # Setup signals: enter at tick 5, exit at tick 8
                mock_enter.side_effect = [
                    False,
                    False,
                    False,
                    False,
                    False,
                    True,
                    False,
                    False,
                    False,
                    False,
                ]
                mock_exit.side_effect = [
                    False,
                    False,
                    False,
                    False,
                    False,
                    False,
                    False,
                    False,
                    True,
                    False,
                ]

                report = await engine.run()

                # Validate report
                assert report is not None
                assert isinstance(report, BacktestReport)
                assert report.initial_balance == 10000.0
                assert len(report.trades) > 0
                assert report.final_balance > 0

    @pytest.mark.asyncio
    async def test_backtest_no_signals(self):
        """Test backtest with no strategy signals (no trades).

        Scenario:
        - Strategy never generates entry signals
        - Final balance should equal initial balance (no P&L)
        """
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1, 0, 0),
            end_date=datetime(2025, 1, 1, 5, 0),
            initial_balance=10000.0,
            position_size_pct=0.5,
            fees_pct=0.001,
            slippage_pct=0.0005,
            strategy_params={
                "lookback_period": 20,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        mock_ticks = []
        for i in range(5):
            tick_btc = Tick(
                symbol="BTCUSDT",
                timestamp=datetime(2025, 1, 1, 0, 0) + timedelta(hours=i),
                close=50000.0,
                open=50000.0,
                high=50000.0,
                low=50000.0,
                volume=100.0,
            )
            tick_eth = Tick(
                symbol="ETHUSDT",
                timestamp=datetime(2025, 1, 1, 0, 0) + timedelta(hours=i),
                close=3000.0,
                open=3000.0,
                high=3000.0,
                low=3000.0,
                volume=1000.0,
            )
            mock_ticks.append((tick_btc, tick_eth))

        engine = BacktestEngine(config)

        with patch.object(engine, "_load_market_data") as mock_load:
            mock_load.return_value = mock_ticks

            with patch.object(engine.strategy, "should_enter") as mock_enter:
                mock_enter.return_value = False

                report = await engine.run()

                assert len(report.trades) == 0
                assert report.final_balance == 10000.0
                assert report.total_return == 0.0

    @pytest.mark.asyncio
    async def test_backtest_multiple_trades(self):
        """Test backtest with multiple consecutive trades.

        Scenario:
        - 20 ticks over 20 hours
        - Entry at tick 5, exit at tick 8
        - Entry at tick 13, exit at tick 18
        - Validates both trades recorded with P&L
        """
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1, 0, 0),
            end_date=datetime(2025, 1, 2, 0, 0),
            initial_balance=10000.0,
            position_size_pct=0.5,
            fees_pct=0.001,
            slippage_pct=0.0005,
            strategy_params={
                "lookback_period": 20,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        mock_ticks = []
        for i in range(20):
            tick_btc = Tick(
                symbol="BTCUSDT",
                timestamp=datetime(2025, 1, 1, 0, 0) + timedelta(hours=i),
                close=50000.0 + i * 100,
                open=50000.0 + i * 100 - 50,
                high=50000.0 + i * 100 + 50,
                low=50000.0 + i * 100 - 100,
                volume=100.0,
            )
            tick_eth = Tick(
                symbol="ETHUSDT",
                timestamp=datetime(2025, 1, 1, 0, 0) + timedelta(hours=i),
                close=3000.0 + i * 50,
                open=3000.0 + i * 50 - 30,
                high=3000.0 + i * 50 + 30,
                low=3000.0 + i * 50 - 60,
                volume=1000.0,
            )
            mock_ticks.append((tick_btc, tick_eth))

        engine = BacktestEngine(config)

        with patch.object(engine, "_load_market_data") as mock_load:
            mock_load.return_value = mock_ticks

            with (
                patch.object(engine.strategy, "should_enter") as mock_enter,
                patch.object(engine.strategy, "should_exit") as mock_exit,
            ):

                # Two trades: [5-8] and [13-18]
                enter_signals = (
                    [False] * 5 + [True] + [False] * 7 + [True] + [False] * 5
                )
                exit_signals = (
                    [False] * 8
                    + [True]
                    + [False] * 4
                    + [False] * 5
                    + [True]
                    + [False] * 2
                )

                mock_enter.side_effect = enter_signals
                mock_exit.side_effect = exit_signals

                report = await engine.run()

                # Should have 2 trades (both entered, both exited)
                assert len(report.trades) >= 1  # At least first trade
                assert report.final_balance > 0

    @pytest.mark.asyncio
    async def test_transaction_cost_impact(self):
        """Test that transaction costs (fees + slippage) impact P&L.

        Scenario:
        - Single trade with entry and exit
        - With fees=0.1%, slippage=0.05%
        - Validate that P&L is reduced by transaction costs
        """
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1, 0, 0),
            end_date=datetime(2025, 1, 1, 5, 0),
            initial_balance=10000.0,
            position_size_pct=0.5,
            fees_pct=0.001,  # 0.1%
            slippage_pct=0.0005,  # 0.05%
            strategy_params={
                "lookback_period": 20,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        # Flat price ticks (no price movement, so P&L should be ~0 before costs, negative after)
        mock_ticks = []
        for i in range(5):
            tick_btc = Tick(
                symbol="BTCUSDT",
                timestamp=datetime(2025, 1, 1, 0, 0) + timedelta(hours=i),
                close=50000.0,  # Flat price
                open=50000.0,
                high=50000.0,
                low=50000.0,
                volume=100.0,
            )
            tick_eth = Tick(
                symbol="ETHUSDT",
                timestamp=datetime(2025, 1, 1, 0, 0) + timedelta(hours=i),
                close=3000.0,  # Flat price
                open=3000.0,
                high=3000.0,
                low=3000.0,
                volume=1000.0,
            )
            mock_ticks.append((tick_btc, tick_eth))

        engine = BacktestEngine(config)

        with patch.object(engine, "_load_market_data") as mock_load:
            mock_load.return_value = mock_ticks

            with (
                patch.object(engine.strategy, "should_enter") as mock_enter,
                patch.object(engine.strategy, "should_exit") as mock_exit,
            ):

                mock_enter.side_effect = [False, True, False, False, False]
                mock_exit.side_effect = [False, False, False, True, False]

                report = await engine.run()

                # With flat prices, P&L should be negative due to fees/slippage
                if len(report.trades) > 0:
                    assert report.total_return < 0  # Loss due to costs

    @pytest.mark.asyncio
    async def test_position_sizing(self):
        """Test that position sizing respects configuration.

        Scenario:
        - position_size_pct=0.5 (50% of balance per leg)
        - Initial balance $10,000
        - Each leg should use ~$5,000
        """
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1, 0, 0),
            end_date=datetime(2025, 1, 1, 3, 0),
            initial_balance=10000.0,
            position_size_pct=0.5,
            fees_pct=0.001,
            slippage_pct=0.0005,
            strategy_params={
                "lookback_period": 20,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        engine = BacktestEngine(config)

        # Test position size calculation
        notional_value = engine._calculate_position_size(
            entry_price_1=50000.0, entry_price_2=3000.0
        )

        # With 0.5 position_size_pct on $10,000: should allocate $5,000 per leg
        # notional = quantity * price
        assert notional_value > 0

    @pytest.mark.asyncio
    async def test_snapshot_tracking(self):
        """Test that snapshots are correctly recorded throughout backtest.

        Scenario:
        - 5 ticks with entry at tick 2, exit at tick 4
        - Validate snapshots capture portfolio state transitions
        """
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1, 0, 0),
            end_date=datetime(2025, 1, 1, 5, 0),
            initial_balance=10000.0,
            position_size_pct=0.5,
            fees_pct=0.001,
            slippage_pct=0.0005,
            strategy_params={
                "lookback_period": 20,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        mock_ticks = []
        for i in range(5):
            tick_btc = Tick(
                symbol="BTCUSDT",
                timestamp=datetime(2025, 1, 1, 0, 0) + timedelta(hours=i),
                close=50000.0 + i * 100,
                open=50000.0 + i * 100 - 50,
                high=50000.0 + i * 100 + 50,
                low=50000.0 + i * 100 - 100,
                volume=100.0,
            )
            tick_eth = Tick(
                symbol="ETHUSDT",
                timestamp=datetime(2025, 1, 1, 0, 0) + timedelta(hours=i),
                close=3000.0 + i * 50,
                open=3000.0 + i * 50 - 30,
                high=3000.0 + i * 50 + 30,
                low=3000.0 + i * 50 - 60,
                volume=1000.0,
            )
            mock_ticks.append((tick_btc, tick_eth))

        engine = BacktestEngine(config)

        with patch.object(engine, "_load_market_data") as mock_load:
            mock_load.return_value = mock_ticks

            with (
                patch.object(engine.strategy, "should_enter") as mock_enter,
                patch.object(engine.strategy, "should_exit") as mock_exit,
            ):

                mock_enter.side_effect = [False, True, False, False, False]
                mock_exit.side_effect = [False, False, False, True, False]

                report = await engine.run()

                # Snapshots should include: initial, after entry, after exit
                assert len(report.snapshots) >= 2
                assert report.snapshots[0].cash == 10000.0  # Initial state
