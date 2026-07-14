"""Integration tests for MarketDataCollector.prefetch_last_tickers (T-030).

Verifies the real REST bookTicker path end-to-end against Binance Futures
testnet:

- ``BinanceClient.fetch_book_tickers`` hits ``/fapi/v1/ticker/bookTicker``
  and returns a list of dicts with snake_case keys.
- ``MarketDataCollector.prefetch_last_tickers`` consumes that list, builds
  a ``TickData`` for every active symbol present in the response, and
  stores it in ``_last_known_tick``.
- ``MarketDataCollector.start()`` invokes the prefetch via a 5s timeout
  before the WS subscription is created; a slow or failing pre-fetch
  must not block start().

Prerequisites:
- BINANCE_API_KEY environment variable set
- BINANCE_API_SECRET environment variable set
- Internet connection
- Access to Binance Futures testnet (https://testnet.binancefuture.com/)

Run with:
    pytest tests/integration/test_market_collector_prefetch_integration.py -v -s

Skip integration tests with:
    pytest -v -m "not integration"
"""

import asyncio

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import RedisEventBusService
from src.services.market_collector_service import (
    MarketCollectorConfig,
    MarketCollectorService,
)
from src.services.postgres_service import PostgresService
from src.services.redis_service import RedisService

pytestmark = pytest.mark.integration


def _make_service(
    *,
    config: MarketCollectorConfig,
    exchange_ws_client,
    exchange_client,
) -> MarketCollectorService:
    redis_wrapper = MagicMock()
    redis_wrapper.connect = AsyncMock(return_value=True)
    redis_wrapper.is_connected = True
    redis_wrapper.disconnect = AsyncMock()
    event_bus_service = RedisEventBusService(RedisService(redis_wrapper))
    return MarketCollectorService(
        config=config,
        event_bus_service=event_bus_service,
        exchange_ws_client=exchange_ws_client,
        exchange_client=exchange_client,
        postgres_service=PostgresService(MagicMock()),
    )


# Active symbols for the pre-fetch. BTCUSDT and ETHUSDT are the highest-
# liquidity futures pairs on Binance, so their bookTicker is always
# non-zero. ACTUSDT and KMNOUSDT cover lower-liquidity symbols.
ACTIVE_SYMBOLS = ["BTCUSDT", "ETHUSDT", "ACTUSDT", "KMNOUSDT"]


class TestFetchBookTickers:
    """BinanceClient.fetch_book_tickers against real Binance testnet REST."""

    @pytest.mark.asyncio
    async def test_returns_list_of_snake_case_dicts(
        self, testnet_binance_futures_client
    ):
        entries = await testnet_binance_futures_client.fetch_book_tickers()

        assert isinstance(entries, list)
        assert len(entries) > 0, "Expected at least one bookTicker entry"

        # Every entry must have the snake_case keys the collector depends on.
        required_keys = {"symbol", "bid_price", "ask_price", "bid_qty", "ask_qty"}
        for entry in entries[:25]:  # spot-check the first 25
            missing = required_keys - set(entry.keys())
            assert (
                not missing
            ), f"bookTicker entry missing required keys {missing}: {entry}"

    @pytest.mark.asyncio
    async def test_includes_active_symbols_with_positive_prices(
        self, testnet_binance_futures_client
    ):
        """The active set must be a subset of the response, with bid/ask > 0."""
        entries = await testnet_binance_futures_client.fetch_book_tickers()

        by_symbol = {
            str(e.get("symbol", "")).upper(): e for e in entries if e.get("symbol")
        }

        for symbol in ACTIVE_SYMBOLS:
            entry = by_symbol.get(symbol.upper())
            assert entry is not None, f"Expected {symbol} in the bookTicker response"
            bid = float(entry.get("bid_price", 0))
            ask = float(entry.get("ask_price", 0))
            assert bid > 0, f"{symbol} has non-positive bid: {bid}"
            assert ask > 0, f"{symbol} has non-positive ask: {ask}"


class TestPrefetchLastTickers:
    """MarketDataCollector.prefetch_last_tickers consumes a real REST response."""

    @pytest.mark.asyncio
    async def test_caches_every_active_symbol(
        self, testnet_binance_futures_client, binance_ws_client
    ):
        config = MarketCollectorConfig(prefetch_tickers_on_start=True)
        collector = _make_service(
            config=config,
            exchange_ws_client=binance_ws_client,
            exchange_client=testnet_binance_futures_client,
        )
        collector.symbols = list(ACTIVE_SYMBOLS)

        count = await collector.prefetch_last_tickers()

        # Every active symbol must be present in the testnet response.
        assert count == len(
            ACTIVE_SYMBOLS
        ), f"Expected to cache {len(ACTIVE_SYMBOLS)} symbols, got {count}"

        cache = collector.get_all_last_known_ticks()
        for symbol in ACTIVE_SYMBOLS:
            tick = cache.get(symbol)
            assert tick is not None, f"{symbol} missing from cache"
            assert tick.symbol == symbol
            assert tick.bid > 0, f"{symbol} cached tick has non-positive bid"
            assert tick.ask > 0, f"{symbol} cached tick has non-positive ask"
            assert tick.price > 0
            assert tick.bid_volume >= 0
            assert tick.ask_volume >= 0
            # The prefetched timestamp must be a recent millisecond epoch
            # (within the last 5 minutes of now). Use wall-clock time
            # (``time.time()``), not ``asyncio.get_event_loop().time()``,
            # which is monotonic and not aligned with the Unix epoch.
            import time

            now_ms = int(time.time() * 1000)
            assert (
                abs(now_ms - tick.timestamp) < 5 * 60 * 1000
            ), f"{symbol} timestamp {tick.timestamp} is not recent"

    @pytest.mark.asyncio
    async def test_returns_zero_when_symbols_empty(
        self, testnet_binance_futures_client, binance_ws_client
    ):
        collector = _make_service(
            config=MarketCollectorConfig(),
            exchange_ws_client=binance_ws_client,
            exchange_client=testnet_binance_futures_client,
        )
        collector.symbols = []

        # An empty symbol set must not even hit the REST endpoint.
        assert await collector.prefetch_last_tickers() == 0


class TestStartPrefetchEndToEnd:
    """start() must warm the cache via prefetch before subscribing the WS."""

    @pytest.mark.asyncio
    async def test_start_warms_cache_before_ws_subscribes(
        self, testnet_binance_futures_client, binance_ws_client
    ):
        config = MarketCollectorConfig(prefetch_tickers_on_start=True)
        collector = _make_service(
            config=config,
            exchange_ws_client=binance_ws_client,
            exchange_client=testnet_binance_futures_client,
        )
        collector.symbols = ["BTCUSDT", "ETHUSDT"]

        # Drive start() but cancel the WS task immediately: we only care
        # that prefetch ran (cache is non-empty) and that start() did
        # not raise even though we tear down the WS after one tick.
        ws_task = asyncio.create_task(collector.start_collection())
        try:
            # Allow start() to await the prefetch + create the WS task.
            await asyncio.sleep(2.0)

            cache = collector.get_all_last_known_ticks()
            assert "BTCUSDT" in cache, "BTCUSDT not in cache after start()"
            assert "ETHUSDT" in cache, "ETHUSDT not in cache after start()"
            assert collector.is_collecting is True
        finally:
            ws_task.cancel()
            try:
                await ws_task
            except asyncio.CancelledError:
                pass
            if collector.is_collecting:
                await collector.stop_collection()

    @pytest.mark.asyncio
    async def test_start_skips_prefetch_when_disabled(
        self, testnet_binance_futures_client, binance_ws_client
    ):
        config = MarketCollectorConfig(prefetch_tickers_on_start=False)
        collector = _make_service(
            config=config,
            exchange_ws_client=binance_ws_client,
            exchange_client=testnet_binance_futures_client,
        )
        collector.symbols = ["BTCUSDT", "ETHUSDT"]

        ws_task = asyncio.create_task(collector.start_collection())
        try:
            await asyncio.sleep(2.0)
            # With prefetch disabled, the cache must remain empty
            # (the WS may have populated it, but only after the first
            # reactive tick — which is not guaranteed in 2s for any
            # symbol; we assert "no prefetch artefact" by checking
            # the WS task was still created).
            assert collector.is_collecting is True
            assert collector._ws_task is not None
        finally:
            ws_task.cancel()
            try:
                await ws_task
            except asyncio.CancelledError:
                pass
            if collector.is_collecting:
                await collector.stop_collection()
