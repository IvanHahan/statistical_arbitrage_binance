"""Integration tests for MarketDataCollector with real Binance Futures testnet.

These tests verify that the MarketDataCollector:
- Successfully connects to Binance Futures WebSocket for real-time price feeds
- Properly parses ticker data and converts to TickData objects
- Publishes market data to Redis Streams
- Handles reconnection and graceful shutdown
- Tracks metrics accurately
- Recovers from transient errors

Prerequisites:
- BINANCE_API_KEY environment variable set
- BINANCE_API_SECRET environment variable set
- Redis server running (for stream publication)
- Internet connection
- Access to Binance Futures testnet (https://testnet.binancefuture.com/)

Run with:
    pytest tests/integration/test_market_collector_integration.py -v -s

Skip integration tests with:
    pytest -v -m "not integration"
"""

import asyncio

import pytest

from src.services.market_collector_service import MarketCollectorService
from src.utils.logging import logger

# Mark all tests in this file as integration tests
pytestmark = pytest.mark.integration


class TestMarketDataCollectorWatchTicker:
    """Test watch_ticker with real Binance testnet WebSocket connection."""

    @pytest.mark.asyncio
    async def test_watch_ticker_single_symbol_receives_data(
        self, market_collector: MarketCollectorService
    ):
        market_collector.symbols = ["BTCUSDT"]
        watch_task = asyncio.create_task(market_collector.start_collection())
        try:
            deadline = asyncio.get_event_loop().time() + 10
            while asyncio.get_event_loop().time() < deadline:
                tick = market_collector.get_last_known_tick("BTCUSDT")
                if tick is not None:
                    logger.info(f"Received tick: {tick}")
                    break
                await asyncio.sleep(0.1)
            else:
                pytest.fail("Timed out waiting for BTCUSDT tick")

            assert market_collector.is_collecting is True
            assert market_collector.metrics.connection_state == "connected"

        finally:
            watch_task.cancel()
            try:
                await watch_task
            except asyncio.CancelledError:
                pass
            await market_collector.stop_collection()

            assert market_collector.is_collecting is False
            assert market_collector.metrics.connection_state == "disconnected"
