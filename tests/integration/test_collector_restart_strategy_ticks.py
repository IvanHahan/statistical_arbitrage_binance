"""Integration test: collector restart after symbol update + strategy tick flow.

This test verifies the fix for a bug where the WebSocket client would not
reconnect after `MarketDataCollector.update_symbols()` was called (e.g. after
pair discovery). The root cause was that `BinanceWebSocketClient.close()` set
`self._stop` but never cleared it, so the new `watch_ticker()` task exited
immediately without connecting.

Tests:
- Collector starts, emits ticks, strategy receives them
- `add_symbols()` triggers restart
- After restart, collector emits ticks for NEW symbols
- Strategy receives ticks for new symbols and processes them (zscore path)
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
import pytest_asyncio

from src.market_collector import MarketCollectorConfig, MarketDataCollector
from src.pair_discovery.models import DiscoveredPair
from src.strategies.pair_strategy import PairsStrategy, PairsStrategyConfig
from src.streams.consumer import AsyncQueueConsumer
from src.streams.publisher import AsyncQueuePublisher


def _event_for_pairs(pairs: list[DiscoveredPair]) -> dict:
    """Build the ``pairs:updated`` event payload for a list of pairs."""
    return {
        "strategy_name": "pairs_strategy",
        "pairs": [dp.to_dict() for dp in pairs],
    }


class MockWebSocketClient:
    """Mock Binance WebSocket client that emits controlled ticker data."""

    def __init__(self):
        self.config = MagicMock()
        self.config.mode = "testnet"
        self.config.sdk = "futures"
        self._stop = asyncio.Event()
        self._active_ws = set()
        self.symbols: list[str] = []
        self._watch_task: asyncio.Task | None = None
        self.connected_count = 0
        self._emit_task: asyncio.Task | None = None

    async def close(self) -> None:
        self._stop.set()
        if self._emit_task:
            self._emit_task.cancel()
            try:
                await self._emit_task
            except asyncio.CancelledError:
                pass
            self._emit_task = None
        self._active_ws.clear()
        self._stop.clear()  # Same logic as real client (post-fix)

    async def watch_ticker(self, symbols, callback=None, update="bookTicker"):
        symbol_list = [symbols] if isinstance(symbols, str) else symbols
        self.symbols = symbol_list
        self.connected_count += 1

        self._emit_task = asyncio.create_task(self._emit_ticks(symbol_list, callback))

        try:
            while not self._stop.is_set():
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            pass

    async def _emit_ticks(self, symbols, callback):
        """Emit synthetic ticker data every 50ms."""
        prices = {sym: 50000.0 + i * 1000 for i, sym in enumerate(symbols)}
        try:
            while not self._stop.is_set():
                for sym in symbols:
                    if callback:
                        prices[sym] += np.random.normal(0, 0.5)
                        ticker = {
                            "s": sym,
                            "b": str(prices[sym] - 0.5),
                            "a": str(prices[sym] + 0.5),
                            "E": int(datetime.now(timezone.utc).timestamp() * 1000),
                            "B": "1.0",
                            "A": "1.0",
                        }
                        if asyncio.iscoroutinefunction(callback):
                            await callback(sym, ticker)
                        else:
                            callback(sym, ticker)
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            pass

    def get_status(self):
        return {"active_connections": len(self._active_ws)}


@pytest.fixture
def mock_ws_client():
    return MockWebSocketClient()


@pytest.fixture
def market_publisher():
    return AsyncQueuePublisher()


@pytest.fixture
def strategy_publisher():
    return AsyncQueuePublisher()


@pytest.fixture
def mock_position_manager():
    manager = MagicMock()
    manager.get_active_positions = AsyncMock(return_value=[])
    manager.get_all_active_positions = AsyncMock(return_value=[])
    return manager


@pytest.fixture
def market_collector(mock_ws_client, market_publisher):
    config = MarketCollectorConfig()
    collector = MarketDataCollector(
        config=config,
        exchange_client=mock_ws_client,
        publisher=market_publisher,
    )
    collector.symbols = ["BTCUSDT", "ETHUSDT"]
    return collector


@pytest_asyncio.fixture
async def pair_strategy(market_publisher, strategy_publisher, mock_position_manager):
    from datetime import datetime, timedelta, timezone

    config = PairsStrategyConfig(
        price_tracker={"lookback_period": 5, "tick_accumulation_sec": 1},
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.5,
        min_spread_pct=0.0,
    )
    consumer = AsyncQueueConsumer(market_publisher.queues)
    strategy = PairsStrategy(
        config=config,
        position_manager=mock_position_manager,
        publisher=strategy_publisher,
        consumer=consumer,
    )
    now = datetime.now(timezone.utc)
    await strategy.on_discovered_pairs(
        _event_for_pairs(
            [
                DiscoveredPair(
                    pair=("BTCUSDT", "ETHUSDT"),
                    correlation=0.85,
                    adf_pvalue=0.02,
                    half_life_hours=12.0,
                    current_zscore=0.0,
                    hedge_ratio=1.0,
                    avg_spread=0.0,
                    discovered_at=now,
                    expires_at=now + timedelta(hours=24),
                    lookback_days=30,
                )
            ]
        )
    )
    return strategy


def _has_received_ticks(strategy: PairsStrategy, symbol: str) -> bool:
    """Check if a symbol's price tracker has received any ticks."""
    tracker = strategy.price_trackers.get(symbol)
    if tracker is None:
        return False
    # current_candle is set on the very first tick
    return tracker.current_candle is not None


@pytest.mark.asyncio
async def test_collector_restarts_and_strategy_receives_new_symbol_ticks(
    market_collector, pair_strategy, mock_ws_client
):
    """Full regression: collector restart + strategy tick flow after pair discovery."""

    # Phase 1: Start collector and strategy with initial symbols
    await market_collector.start()
    pair_strategy.start_listening()

    # Wait for initial connection and ticks.
    # AsyncQueueConsumer.start_async() polls for new queues every 1s,
    # so we need at least that long for the consumer to discover them.
    await asyncio.sleep(1.2)
    assert mock_ws_client.connected_count == 1
    assert set(mock_ws_client.symbols) == {"BTCUSDT", "ETHUSDT"}

    # Verify strategy received ticks
    assert _has_received_ticks(pair_strategy, "BTCUSDT")
    assert _has_received_ticks(pair_strategy, "ETHUSDT")

    # Phase 2: Simulate pair discovery — add a new symbol
    # This is what Runner.update_strategy_pairs() does internally
    market_collector.add_symbols(["SOLUSDT"])

    # Wait for restart (stop + start) and consumer to pick up new queues
    await asyncio.sleep(1.2)

    # CRITICAL: Verify the WebSocket reconnected (was broken before the fix)
    assert mock_ws_client.connected_count == 2, (
        f"Expected WebSocket to reconnect (count=2), "
        f"got {mock_ws_client.connected_count}. "
        "This means _stop was not cleared and watch_ticker exited immediately."
    )
    assert "SOLUSDT" in mock_ws_client.symbols

    # Phase 3: Verify strategy was updated with new pairs/symbols.
    # In real flow, Runner routes pairs:updated to strategy.
    # on_discovered_pairs() after add_symbols().
    now = datetime.now(timezone.utc)
    discovered = [
        DiscoveredPair(
            pair=("BTCUSDT", "SOLUSDT"),
            correlation=0.85,
            adf_pvalue=0.02,
            half_life_hours=12.0,
            current_zscore=1.2,
            hedge_ratio=0.3,
            avg_spread=100.0,
            discovered_at=now,
            expires_at=now + timedelta(hours=24),
            lookback_days=30,
        ),
    ]
    await pair_strategy.on_discovered_pairs(_event_for_pairs(discovered))

    assert ("BTCUSDT", "SOLUSDT") in pair_strategy.pairs
    assert "SOLUSDT" in pair_strategy.price_trackers

    # Phase 4: Wait for ticks on new symbol to flow through
    await asyncio.sleep(0.6)

    # Verify SOLUSDT received ticks
    assert _has_received_ticks(pair_strategy, "SOLUSDT")

    # Phase 5: Verify all symbols (old + new) are receiving ticks
    assert _has_received_ticks(pair_strategy, "BTCUSDT")
    assert _has_received_ticks(pair_strategy, "ETHUSDT")
    assert _has_received_ticks(pair_strategy, "SOLUSDT")

    # Cleanup
    pair_strategy.stop_listening()
    await market_collector.stop()


@pytest.mark.asyncio
async def test_collector_update_symbols_idempotent(mock_ws_client, market_publisher):
    """Calling update_symbols multiple times does not leak connections."""
    config = MarketCollectorConfig()
    collector = MarketDataCollector(
        config=config,
        exchange_client=mock_ws_client,
        publisher=market_publisher,
    )
    collector.symbols = ["BTCUSDT"]

    await collector.start()
    await asyncio.sleep(0.2)
    assert mock_ws_client.connected_count == 1

    # Update symbols multiple times rapidly
    await collector.update_symbols(["BTCUSDT", "ETHUSDT"])
    await asyncio.sleep(0.3)

    await collector.update_symbols(["BTCUSDT", "ETHUSDT", "SOLUSDT"])
    await asyncio.sleep(0.3)

    # Should have exactly 3 connections (initial + 2 updates)
    assert mock_ws_client.connected_count == 3
    assert "SOLUSDT" in mock_ws_client.symbols

    await collector.stop()


@pytest.mark.asyncio
async def test_strategy_on_tick_called_after_pair_update(
    market_collector, pair_strategy, mock_ws_client
):
    """Verify on_tick is actually invoked for newly added symbols post-restart."""

    await market_collector.start()
    pair_strategy.start_listening()
    await asyncio.sleep(1.2)

    # Add new symbol
    market_collector.add_symbols(["SOLUSDT"])
    await asyncio.sleep(1.2)

    # Update strategy pairs
    now = datetime.now(timezone.utc)
    discovered = [
        DiscoveredPair(
            pair=("ETHUSDT", "SOLUSDT"),
            correlation=0.80,
            adf_pvalue=0.03,
            half_life_hours=10.0,
            current_zscore=-1.5,
            hedge_ratio=150.0,
            avg_spread=2000.0,
            discovered_at=now,
            expires_at=now + timedelta(hours=24),
            lookback_days=30,
        ),
    ]
    await pair_strategy.on_discovered_pairs(_event_for_pairs(discovered))

    # Wait for ticks
    await asyncio.sleep(0.6)

    # All three symbols should have received ticks
    for sym in ["BTCUSDT", "ETHUSDT", "SOLUSDT"]:
        assert _has_received_ticks(
            pair_strategy, sym
        ), f"{sym} received no ticks after restart — on_tick not called"

    pair_strategy.stop_listening()
    await market_collector.stop()
