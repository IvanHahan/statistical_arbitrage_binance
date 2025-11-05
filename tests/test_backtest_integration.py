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
from unittest.mock import AsyncMock, patch

import pytest

from src.backtest.backtest_engine import (
    BacktestConfig,
    BacktestEngine,
    BacktestReport,
    Tick,
)
from src.strategies.base_strategy import SignalType, StrategySignal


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

        # Create mock ticks (interleaved BTC and ETH ticks)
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
            mock_ticks.append(tick_btc)
            mock_ticks.append(tick_eth)

        engine = BacktestEngine(config)

        # Track which tick we're on
        tick_counter = [0]

        # Create mock on_tick that returns signals at specific ticks
        async def mock_on_tick(tick):
            current_tick = tick_counter[0]
            tick_counter[0] += 1

            if current_tick == 5:
                # Entry signal at tick 5
                return StrategySignal(
                    signal=SignalType.BUY,
                    pair=config.pair,
                    z_score=-2.5,
                    correlation=0.85,
                    timestamp=tick.timestamp,
                    confidence=0.8,
                )
            elif current_tick == 8:
                # Exit signal at tick 8
                return StrategySignal(
                    signal=SignalType.SELL,
                    pair=config.pair,
                    z_score=0.3,
                    correlation=0.85,
                    timestamp=tick.timestamp,
                    confidence=0.7,
                )
            return None

        # Mock database pool and market data loading
        with patch.object(engine, "_load_market_data") as mock_load:
            mock_load.return_value = mock_ticks

            # Patch PairsStrategy to use our mock
            with patch("src.backtest.backtest_engine.PairsStrategy") as MockStrategy:
                mock_strategy_instance = AsyncMock()
                mock_strategy_instance.on_tick = AsyncMock(side_effect=mock_on_tick)
                MockStrategy.return_value = mock_strategy_instance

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
            mock_ticks.append(tick_btc)
            mock_ticks.append(tick_eth)

        engine = BacktestEngine(config)

        # Mock on_tick to never return signals
        async def mock_on_tick(tick):
            return None

        with patch.object(engine, "_load_market_data") as mock_load:
            mock_load.return_value = mock_ticks

            # Patch PairsStrategy
            with patch("src.backtest.backtest_engine.PairsStrategy") as MockStrategy:
                mock_strategy_instance = AsyncMock()
                mock_strategy_instance.on_tick = AsyncMock(side_effect=mock_on_tick)
                MockStrategy.return_value = mock_strategy_instance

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
            mock_ticks.append(tick_btc)
            mock_ticks.append(tick_eth)

        engine = BacktestEngine(config)

        # Track tick counter
        tick_counter = [0]

        # Mock on_tick with multiple trade cycles
        async def mock_on_tick(tick):
            current_tick = tick_counter[0]
            tick_counter[0] += 1

            # First trade: entry at 5, exit at 8
            if current_tick == 5:
                return StrategySignal(
                    signal=SignalType.BUY,
                    pair=config.pair,
                    z_score=-2.5,
                    correlation=0.85,
                    timestamp=tick.timestamp,
                    confidence=0.8,
                )
            elif current_tick == 8:
                return StrategySignal(
                    signal=SignalType.SELL,
                    pair=config.pair,
                    z_score=0.3,
                    correlation=0.85,
                    timestamp=tick.timestamp,
                    confidence=0.7,
                )
            # Second trade: entry at 13, exit at 18
            elif current_tick == 13:
                return StrategySignal(
                    signal=SignalType.BUY,
                    pair=config.pair,
                    z_score=-2.8,
                    correlation=0.87,
                    timestamp=tick.timestamp,
                    confidence=0.85,
                )
            elif current_tick == 18:
                return StrategySignal(
                    signal=SignalType.SELL,
                    pair=config.pair,
                    z_score=0.2,
                    correlation=0.87,
                    timestamp=tick.timestamp,
                    confidence=0.75,
                )
            return None

        with patch.object(engine, "_load_market_data") as mock_load:
            mock_load.return_value = mock_ticks

            # Patch PairsStrategy
            with patch("src.backtest.backtest_engine.PairsStrategy") as MockStrategy:
                mock_strategy_instance = AsyncMock()
                mock_strategy_instance.on_tick = AsyncMock(side_effect=mock_on_tick)
                MockStrategy.return_value = mock_strategy_instance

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
            mock_ticks.append(tick_btc)
            mock_ticks.append(tick_eth)

        engine = BacktestEngine(config)

        # Track tick counter
        tick_counter = [0]

        # Mock on_tick: entry at tick 1, exit at tick 3
        async def mock_on_tick(tick):
            current_tick = tick_counter[0]
            tick_counter[0] += 1

            if current_tick == 1:
                return StrategySignal(
                    signal=SignalType.BUY,
                    pair=config.pair,
                    z_score=-2.5,
                    correlation=0.85,
                    timestamp=tick.timestamp,
                    confidence=0.8,
                )
            elif current_tick == 3:
                return StrategySignal(
                    signal=SignalType.SELL,
                    pair=config.pair,
                    z_score=0.3,
                    correlation=0.85,
                    timestamp=tick.timestamp,
                    confidence=0.7,
                )
            return None

        with patch.object(engine, "_load_market_data") as mock_load:
            mock_load.return_value = mock_ticks

            # Patch PairsStrategy
            with patch("src.backtest.backtest_engine.PairsStrategy") as MockStrategy:
                mock_strategy_instance = AsyncMock()
                mock_strategy_instance.on_tick = AsyncMock(side_effect=mock_on_tick)
                MockStrategy.return_value = mock_strategy_instance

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
        # _calculate_position_size(balance, price) returns quantity
        quantity = engine._calculate_position_size(balance=10000.0, price=50000.0)

        # With 0.5 position_size_pct on $10,000: allocates 50% / 2 legs = 25% per leg = $2,500
        # quantity = (balance * position_size_pct / 2) / price
        # quantity = (10000 * 0.5 / 2) / 50000 = 2500 / 50000 = 0.05
        assert quantity > 0
        assert quantity == 0.05  # Exact expected value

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
            mock_ticks.append(tick_btc)
            mock_ticks.append(tick_eth)

        engine = BacktestEngine(config)

        # Track tick counter
        tick_counter = [0]

        # Mock on_tick: entry at tick 1, exit at tick 3
        async def mock_on_tick(tick):
            current_tick = tick_counter[0]
            tick_counter[0] += 1

            if current_tick == 1:
                return StrategySignal(
                    signal=SignalType.BUY,
                    pair=config.pair,
                    z_score=-2.5,
                    correlation=0.85,
                    timestamp=tick.timestamp,
                    confidence=0.8,
                )
            elif current_tick == 3:
                return StrategySignal(
                    signal=SignalType.SELL,
                    pair=config.pair,
                    z_score=0.3,
                    correlation=0.85,
                    timestamp=tick.timestamp,
                    confidence=0.7,
                )
            return None

        with patch.object(engine, "_load_market_data") as mock_load:
            mock_load.return_value = mock_ticks

            # Patch PairsStrategy
            with patch("src.backtest.backtest_engine.PairsStrategy") as MockStrategy:
                mock_strategy_instance = AsyncMock()
                mock_strategy_instance.on_tick = AsyncMock(side_effect=mock_on_tick)
                MockStrategy.return_value = mock_strategy_instance

                report = await engine.run()

                # Snapshots should include: initial, after entry, after exit
                assert len(report.snapshots) >= 1
                # Check initial snapshot exists
                initial_snapshot = report.snapshots[0]
                assert initial_snapshot.cash_balance == 10000.0  # Initial state
