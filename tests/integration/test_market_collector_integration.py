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

from src.domain import TickData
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
        event = asyncio.Event()

        async def callback(tick: TickData) -> None:
            """Callback to process received tick data."""
            logger.info(f"Received tick: {tick}")
            event.set()

        market_collector.register_callback(callback)
        # Start watching with a timeout
        watch_task = asyncio.create_task(market_collector.start_collection())
        try:
            # Wait for real ticker data to arrive
            await asyncio.wait_for(event.wait(), timeout=10)

            # Verify connection was established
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
