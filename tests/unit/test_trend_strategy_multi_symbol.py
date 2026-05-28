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
from src.strategies.price_tracker import PriceTrackerConfig, TrendAnalysis
from src.strategies.trend_strategy import (
    TrendStrategy,
    TrendStrategyConfig,
)
from src.streams.publisher import BasePublisher


@pytest.fixture
def multi_symbol_config() -> TrendStrategyConfig:
    """Create configuration with multiple symbols."""
    return TrendStrategyConfig(
        symbols=["BTCUSDT", "ETHUSDT", "BNBUSDT"],
        price_tracker=PriceTrackerConfig(
            fast_ema_period=12,
            slow_ema_period=26,
            lookback_period=100,
            tick_accumulation_sec=0.5,
        ),
        rsi_overbought=70.0,
        rsi_oversold=30.0,
        min_adx=25.0,
        min_ema_diff_pct=0.001,
        max_positions=1,
        stream_prefix="market_data",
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


def _make_candle(close_price: float, i: int = 0) -> Candlestick:
    """Helper to create a Candlestick with valid fields."""
    return Candlestick(
        open=float(close_price * 0.999),
        high=float(close_price * 1.01),
        low=float(close_price * 0.99),
        close=float(close_price),
        volume=100.0,
        slow_ema=0.0,
        fast_ema=0.0,
        open_time=float(i),
        close_time=float(i),
    )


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
            "BTCUSDT": [_make_candle(50000.0 + i, i) for i in range(100)],
            "ETHUSDT": [_make_candle(3000.0 + i, i) for i in range(100)],
            "BNBUSDT": [_make_candle(400.0 + i, i) for i in range(100)],
        }

        multi_symbol_strategy.load_historical_data(ticks_histories)

        # Verify each symbol has data loaded
        for symbol in multi_symbol_strategy.symbols:
            tracker = multi_symbol_strategy.price_trackers[symbol]
            assert tracker.get_buffer_size() == 100

    def test_tick_routing_to_correct_symbol(self, multi_symbol_strategy):
        """Test that ticks are routed to the correct symbol's price tracker."""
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

        import asyncio

        asyncio.run(multi_symbol_strategy.on_tick(btc_tick))
        asyncio.run(multi_symbol_strategy.on_tick(eth_tick))

    def test_untracked_symbol_handling(self, multi_symbol_strategy):
        """Test handling of ticks for untracked symbols."""
        unknown_tick = TickData(
            symbol="DOGEUSDT",
            price=0.1,
            volume=1000.0,
            bid=0.099,
            ask=0.101,
            bid_volume=500.0,
            ask_volume=500.0,
            timestamp=1000,
        )

        import asyncio

        asyncio.run(multi_symbol_strategy.on_tick(unknown_tick))


class TestMultiSymbolTrendAnalysis:
    """Test trend analysis for multiple symbols."""

    def test_independent_trend_analysis(self, multi_symbol_strategy):
        """Test that each symbol's trend is analyzed independently."""
        # Create uptrend for BTC
        for i in range(100):
            multi_symbol_strategy.price_trackers["BTCUSDT"].add_candlestick(
                _make_candle(50000 + i * 10, i)
            )
            multi_symbol_strategy.price_trackers["ETHUSDT"].add_candlestick(
                _make_candle(3100 - i * 10, i)
            )

        btc_analysis = multi_symbol_strategy.price_trackers["BTCUSDT"].analyze_trend()
        eth_analysis = multi_symbol_strategy.price_trackers["ETHUSDT"].analyze_trend()

        assert btc_analysis is not None
        assert eth_analysis is not None
        # BTC should show uptrend
        assert btc_analysis.trend_direction == 1
        assert btc_analysis.ema_diff > 0

        # ETH should show downtrend
        assert eth_analysis.trend_direction == -1
        assert eth_analysis.ema_diff < 0


class TestMultiSymbolPositionManagement:
    """Test position management for multiple symbols."""

    @pytest.mark.asyncio
    async def test_positions_per_symbol(self, multi_symbol_strategy):
        """Test that positions are managed independently per symbol."""
        btc_position = Position(
            id="btc_pos",
            strategy_type="trend_strategy",
            legs=[
                PositionLeg(
                    id="btc_leg",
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

        for symbol in ["BTCUSDT", "ETHUSDT"]:
            for i in range(100):
                multi_symbol_strategy.price_trackers[symbol].add_candlestick(
                    _make_candle(50000 + i * 10, i)
                )
            # Add a tick to create current_candle for process_symbol
            tick = TickData(
                symbol=symbol,
                price=51000.0,
                volume=1.0,
                bid=50999.0,
                ask=51001.0,
                bid_volume=0.5,
                ask_volume=0.5,
                timestamp=100000,
            )
            multi_symbol_strategy.price_trackers[symbol].add_tick(tick)

        await multi_symbol_strategy.process_symbol("BTCUSDT")
        await multi_symbol_strategy.process_symbol("ETHUSDT")

    @pytest.mark.asyncio
    async def test_max_positions_per_symbol(self, multi_symbol_strategy):
        """Test that max_positions applies per symbol, not globally."""
        btc_position = Position(
            id="btc_pos",
            strategy_type="trend_strategy",
            legs=[
                PositionLeg(
                    id="btc_leg",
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

        analysis = TrendAnalysis(
            rsi=60.0,
            adx=35.0,
            atr=100.0,
            trend_direction=1,
            trend_strength=35.0,
            ema_diff=100.0,
            ema_diff_pct=0.033,
            ema_slope=0.02,
            momentum=0.01,
        )

        signal = await multi_symbol_strategy._should_open_position(
            "ETHUSDT", analysis, n_active_positions=0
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

        multi_symbol_strategy.publisher.publish.assert_called_once()

        call_args = multi_symbol_strategy.publisher.publish.call_args
        import json

        signal_json = call_args[0][1]["data"]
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
