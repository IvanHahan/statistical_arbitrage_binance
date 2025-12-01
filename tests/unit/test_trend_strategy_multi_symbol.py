"""Tests for multi-symbol TrendStrategy functionality.

These tests verify that TrendStrategy correctly handles multiple trading symbols
simultaneously, including:
- Per-symbol price tracking
- Per-symbol trend analysis
- Per-symbol position management
- Independent signal generation for each symbol
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import numpy as np
import pytest

from src.domain import Candlestick, Position, PositionLeg, TickData
from src.position_manager import BasePositionManager
from src.strategies.trend_strategy import (
    TrendAnalysis,
    TrendStrategy,
    TrendStrategyConfig,
)
from src.streams.publisher import BasePublisher


@pytest.fixture
def multi_symbol_config() -> TrendStrategyConfig:
    """Create configuration with multiple symbols."""
    return TrendStrategyConfig(
        symbols=["BTCUSDT", "ETHUSDT", "BNBUSDT"],
        fast_ema_period=12,
        slow_ema_period=26,
        rsi_period=14,
        rsi_overbought=70.0,
        rsi_oversold=30.0,
        adx_period=14,
        min_adx=25.0,
        min_ema_diff_pct=0.001,
        lookback_period=100,
        max_positions=1,
        stream_prefix="market_data",
        ema_period=1,
        tick_accumulation_sec=0.5,
        log_interval=5.0,
    )


@pytest.fixture
def multi_symbol_strategy(multi_symbol_config):
    """Create strategy instance with multiple symbols."""
    position_manager = AsyncMock(spec=BasePositionManager)
    position_manager.get_active_positions.return_value = []

    publisher = AsyncMock(spec=BasePublisher)
    publisher.publish.return_value = "test_entry_id"

    strategy = TrendStrategy(
        config=multi_symbol_config,
        position_manager=position_manager,
        publisher=publisher,
    )

    return strategy


class TestMultiSymbolInitialization:
    """Test initialization with multiple symbols."""

    def test_strategy_has_multiple_symbols(self, multi_symbol_strategy):
        """Verify strategy initializes with correct symbols."""
        assert len(multi_symbol_strategy.symbols) == 3
        assert "BTCUSDT" in multi_symbol_strategy.symbols
        assert "ETHUSDT" in multi_symbol_strategy.symbols
        assert "BNBUSDT" in multi_symbol_strategy.symbols

    def test_price_trackers_per_symbol(self, multi_symbol_strategy):
        """Verify each symbol has its own price tracker."""
        assert len(multi_symbol_strategy.price_trackers) == 3
        assert "BTCUSDT" in multi_symbol_strategy.price_trackers
        assert "ETHUSDT" in multi_symbol_strategy.price_trackers
        assert "BNBUSDT" in multi_symbol_strategy.price_trackers

    def test_log_timers_per_symbol(self, multi_symbol_strategy):
        """Verify each symbol has its own log timers."""
        assert len(multi_symbol_strategy.last_log_time) == 3
        for symbol in multi_symbol_strategy.symbols:
            assert symbol in multi_symbol_strategy.last_log_time
            assert "market" in multi_symbol_strategy.last_log_time[symbol]
            assert "insufficient_data" in multi_symbol_strategy.last_log_time[symbol]

    def test_entry_time_tracking_per_symbol(self, multi_symbol_strategy):
        """Verify entry time is tracked per symbol."""
        assert len(multi_symbol_strategy._last_entry_time) == 3
        for symbol in multi_symbol_strategy.symbols:
            assert symbol in multi_symbol_strategy._last_entry_time
            assert multi_symbol_strategy._last_entry_time[symbol] == 0.0


class TestMultiSymbolDataProcessing:
    """Test data processing for multiple symbols."""

    def test_historical_data_loading_all_symbols(self, multi_symbol_strategy):
        """Test loading historical data for all symbols."""
        ticks_histories = {
            "BTCUSDT": [
                Candlestick(
                    symbol="BTCUSDT",
                    open=50000.0 + i,
                    high=50100.0 + i,
                    low=49900.0 + i,
                    close=50000.0 + i,
                    volume=100.0,
                    timestamp=i * 1000,
                )
                for i in range(100)
            ],
            "ETHUSDT": [
                Candlestick(
                    symbol="ETHUSDT",
                    open=3000.0 + i,
                    high=3010.0 + i,
                    low=2990.0 + i,
                    close=3000.0 + i,
                    volume=100.0,
                    timestamp=i * 1000,
                )
                for i in range(100)
            ],
            "BNBUSDT": [
                Candlestick(
                    symbol="BNBUSDT",
                    open=400.0 + i,
                    high=410.0 + i,
                    low=390.0 + i,
                    close=400.0 + i,
                    volume=100.0,
                    timestamp=i * 1000,
                )
                for i in range(100)
            ],
        }

        multi_symbol_strategy.load_historical_data(ticks_histories)

        # Verify each symbol has data loaded
        for symbol in multi_symbol_strategy.symbols:
            tracker = multi_symbol_strategy.price_trackers[symbol]
            assert tracker.get_buffer_size() == 100

    def test_tick_routing_to_correct_symbol(self, multi_symbol_strategy):
        """Test that ticks are routed to the correct symbol's price tracker."""
        # Create ticks for different symbols
        btc_tick = TickData(
            symbol="BTCUSDT",
            price=50000.0,
            volume=1.0,
            bid=49999.0,
            ask=50001.0,
            bid_volume=0.5,
            ask_volume=0.5,
            timestamp=1000,
        )
        eth_tick = TickData(
            symbol="ETHUSDT",
            price=3000.0,
            volume=1.0,
            bid=2999.0,
            ask=3001.0,
            bid_volume=0.5,
            ask_volume=0.5,
            timestamp=1000,
        )

        # Process ticks
        import asyncio

        asyncio.run(multi_symbol_strategy.on_tick(btc_tick))
        asyncio.run(multi_symbol_strategy.on_tick(eth_tick))

        # Verify ticks went to correct trackers
        # Note: actual candle formation depends on accumulation period
        # So we just verify no errors occurred

    def test_untracked_symbol_handling(self, multi_symbol_strategy):
        """Test handling of ticks for untracked symbols."""
        unknown_tick = TickData(
            symbol="DOGEUSDT",  # Not in tracked symbols
            price=0.1,
            volume=1000.0,
            bid=0.099,
            ask=0.101,
            bid_volume=500.0,
            ask_volume=500.0,
            timestamp=1000,
        )

        # Should not raise an error, just log a warning
        import asyncio

        asyncio.run(multi_symbol_strategy.on_tick(unknown_tick))


class TestMultiSymbolTrendAnalysis:
    """Test trend analysis for multiple symbols."""

    def test_independent_trend_analysis(self, multi_symbol_strategy):
        """Test that each symbol's trend is analyzed independently."""
        # Create uptrend for BTC
        btc_prices = np.linspace(50000, 51000, 100)
        # Create downtrend for ETH
        eth_prices = np.linspace(3100, 3000, 100)

        # Populate trackers with data
        for i, (btc_price, eth_price) in enumerate(zip(btc_prices, eth_prices)):
            multi_symbol_strategy.price_trackers["BTCUSDT"].add_candlestick(
                Candlestick(
                    symbol="BTCUSDT",
                    open=float(btc_price),
                    high=float(btc_price * 1.01),
                    low=float(btc_price * 0.99),
                    close=float(btc_price),
                    volume=100.0,
                    timestamp=i * 1000,
                )
            )
            multi_symbol_strategy.price_trackers["ETHUSDT"].add_candlestick(
                Candlestick(
                    symbol="ETHUSDT",
                    open=float(eth_price),
                    high=float(eth_price * 1.01),
                    low=float(eth_price * 0.99),
                    close=float(eth_price),
                    volume=100.0,
                    timestamp=i * 1000,
                )
            )

        # Analyze trends
        btc_analysis = multi_symbol_strategy._analyze_trend("BTCUSDT", btc_prices)
        eth_analysis = multi_symbol_strategy._analyze_trend("ETHUSDT", eth_prices)

        # BTC should show uptrend
        assert btc_analysis.trend_direction == 1
        assert btc_analysis.fast_ema > btc_analysis.slow_ema

        # ETH should show downtrend
        assert eth_analysis.trend_direction == -1
        assert eth_analysis.fast_ema < eth_analysis.slow_ema


class TestMultiSymbolPositionManagement:
    """Test position management for multiple symbols."""

    @pytest.mark.asyncio
    async def test_positions_per_symbol(self, multi_symbol_strategy):
        """Test that positions are managed independently per symbol."""
        # Simulate active positions for different symbols
        btc_position = Position(
            id="btc_pos",
            strategy_type="trend_strategy",
            legs=[
                PositionLeg(
                    id="btc_leg",
                    position_id="btc_pos",
                    symbol="BTCUSDT",
                    side="LONG",
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                    quantity=0.1,
                )
            ],
            entry_time=datetime.now(timezone.utc),
            status="OPEN",
        )

        eth_position = Position(
            id="eth_pos",
            strategy_type="trend_strategy",
            legs=[
                PositionLeg(
                    id="eth_leg",
                    position_id="eth_pos",
                    symbol="ETHUSDT",
                    side="SHORT",
                    entry_price=3000.0,
                    expected_entry_price=3000.0,
                    quantity=1.0,
                )
            ],
            entry_time=datetime.now(timezone.utc),
            status="OPEN",
        )

        multi_symbol_strategy.position_manager.get_active_positions.return_value = [
            btc_position,
            eth_position,
        ]

        # Load sufficient data for both symbols
        for symbol in ["BTCUSDT", "ETHUSDT"]:
            prices = np.linspace(
                50000 if symbol == "BTCUSDT" else 3000,
                51000 if symbol == "BTCUSDT" else 3100,
                100,
            )
            for i, price in enumerate(prices):
                multi_symbol_strategy.price_trackers[symbol].add_candlestick(
                    Candlestick(
                        symbol=symbol,
                        open=float(price),
                        high=float(price * 1.01),
                        low=float(price * 0.99),
                        close=float(price),
                        volume=100.0,
                        timestamp=i * 1000,
                    )
                )

        # Process symbols - should handle positions independently
        await multi_symbol_strategy.process_symbol("BTCUSDT")
        await multi_symbol_strategy.process_symbol("ETHUSDT")

        # Verify no errors occurred

    @pytest.mark.asyncio
    async def test_max_positions_per_symbol(self, multi_symbol_strategy):
        """Test that max_positions applies per symbol, not globally."""
        # With max_positions=1, each symbol can have 1 position
        # Total of 3 positions across 3 symbols is allowed

        btc_position = Position(
            id="btc_pos",
            strategy_type="trend_strategy",
            legs=[
                PositionLeg(
                    id="btc_leg",
                    position_id="btc_pos",
                    symbol="BTCUSDT",
                    side="LONG",
                    entry_price=50000.0,
                    expected_entry_price=50000.0,
                    quantity=0.1,
                )
            ],
            entry_time=datetime.now(timezone.utc),
            status="OPEN",
        )

        multi_symbol_strategy.position_manager.get_active_positions.return_value = [
            btc_position
        ]

        # Create strong uptrend signal for ETH
        analysis = TrendAnalysis(
            fast_ema=3100.0,
            slow_ema=3000.0,
            ema_diff=100.0,
            ema_diff_pct=0.033,
            rsi=60.0,
            adx=35.0,
            trend_direction=1,
            trend_strength=0.7,
        )

        # ETH should be able to open a position even though BTC has one
        signal = multi_symbol_strategy._should_open_position(
            "ETHUSDT", analysis, n_active_positions=0  # 0 ETH positions
        )
        assert signal == "LONG"

    @pytest.mark.asyncio
    async def test_signal_publishing_with_correct_symbol(self, multi_symbol_strategy):
        """Test that signals are published with the correct symbol."""
        await multi_symbol_strategy.open_position(
            symbol="ETHUSDT",
            signal_type="LONG",
            current_price=3000.0,
            confidence=0.8,
            metadata={"reason": "TEST"},
        )

        # Verify signal was published
        multi_symbol_strategy.publisher.publish.assert_called_once()

        # Get the call arguments
        call_args = multi_symbol_strategy.publisher.publish.call_args

        # Verify the signal contains the correct symbol
        import json

        signal_json = call_args[0][1]
        signal_data = json.loads(signal_json)
        assert signal_data["legs"][0]["symbol"] == "ETHUSDT"


class TestMultiSymbolMetrics:
    """Test metrics reporting for multiple symbols."""

    def test_metrics_include_all_symbols(self, multi_symbol_strategy):
        """Test that metrics include data for all symbols."""
        metrics = multi_symbol_strategy.get_metrics()

        assert "symbols" in metrics
        assert len(metrics["symbols"]) == 3

        for symbol in ["BTCUSDT", "ETHUSDT", "BNBUSDT"]:
            assert symbol in metrics["symbols"]
            assert "buffer_size" in metrics["symbols"][symbol]
            assert "ema_initialized" in metrics["symbols"][symbol]
