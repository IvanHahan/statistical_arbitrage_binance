"""Unit tests for the ticker heartbeat (T-029).

The collector caches the last known tick per symbol; the
``TickerHeartbeatJob`` reads the cache on a fixed cadence and
re-publishes to ``market_data:{sym}`` so quiet pairs get a steady
heartbeat. The collector does NOT publish from the cache itself —
publishing is the job's responsibility.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.market_collector.collector import (
    MarketCollectorConfig,
    MarketDataCollector,
)
from src.market_collector.jobs import TickerHeartbeatJob


def _raw_payload(symbol: str, price: float = 100.0) -> dict:
    """Build a fake Binance bookTicker payload (s/b/a/B/A/E fields)."""
    return {
        "s": symbol,
        "b": str(price),
        "a": str(price),
        "B": "1.0",
        "A": "1.0",
        "E": int(datetime.now(timezone.utc).timestamp() * 1000),
    }


@pytest.fixture
def config():
    return MarketCollectorConfig()


@pytest.fixture
def exchange_client():
    client = MagicMock()
    client.watch_ticker = AsyncMock()
    return client


@pytest.fixture
def publisher():
    pub = MagicMock()
    pub.publish = AsyncMock()
    return pub


@pytest.fixture
def collector(config, exchange_client, publisher):
    return MarketDataCollector(
        config=config,
        exchange_client=exchange_client,
        publisher=publisher,
    )


# ===========================================================================
# Collector-side cache
# ===========================================================================


class TestCollectorCache:
    """The collector writes the last known tick on every reactive update
    and never publishes from the cache on its own.
    """

    @pytest.mark.asyncio
    async def test_reactive_update_populates_cache(self, collector):
        collector.symbols = ["ACTUSDT"]
        collector.is_running = True

        await collector._on_ticker_update(
            "ACTUSDT", _raw_payload("ACTUSDT", 0.0105)
        )

        cached = collector.get_last_known_tick("ACTUSDT")
        assert cached is not None
        assert cached.symbol == "ACTUSDT"
        assert cached.price == 0.0105

    @pytest.mark.asyncio
    async def test_reactive_update_publishes_only_reactive_streams(
        self, collector, publisher
    ):
        """No extra publishes beyond the existing reactive path."""
        collector.symbols = ["ACTUSDT"]
        collector.is_running = True

        await collector._on_ticker_update(
            "ACTUSDT", _raw_payload("ACTUSDT", 0.0105)
        )

        # Reactive path publishes to market_data:{sym} and (optionally)
        # market_data:all. No heartbeat leak from the collector.
        assert publisher.publish.await_count == 2
        keys = [c.args[0] for c in publisher.publish.await_args_list]
        assert "market_data:ACTUSDT" in keys
        assert "market_data:all" in keys

    @pytest.mark.asyncio
    async def test_get_all_last_known_ticks_returns_copy(self, collector):
        collector.symbols = ["ACTUSDT", "KMNOUSDT"]
        collector.is_running = True

        await collector._on_ticker_update(
            "ACTUSDT", _raw_payload("ACTUSDT", 0.0105)
        )
        await collector._on_ticker_update(
            "KMNOUSDT", _raw_payload("KMNOUSDT", 1.23)
        )

        all_ticks = collector.get_all_last_known_ticks()
        assert set(all_ticks.keys()) == {"ACTUSDT", "KMNOUSDT"}
        assert all_ticks["ACTUSDT"].price == 0.0105
        assert all_ticks["KMNOUSDT"].price == 1.23

        # Returned dict is a copy, not a reference
        all_ticks["ACTUSDT"] = None
        assert collector.get_last_known_tick("ACTUSDT") is not None

    def test_get_last_known_tick_returns_none_for_unseen_symbol(
        self, collector
    ):
        assert collector.get_last_known_tick("NEVERUSDT") is None


class TestRestartEvictsStaleCache:
    """restart() drops cache entries for symbols no longer active."""

    @pytest.mark.asyncio
    async def test_restart_evicts_symbols_no_longer_active(
        self, collector
    ):
        collector.symbols = ["ACTUSDT", "KMNOUSDT", "OLDUSDT"]
        collector.is_running = False
        await collector._on_ticker_update(
            "ACTUSDT", _raw_payload("ACTUSDT", 0.0105)
        )
        await collector._on_ticker_update(
            "KMNOUSDT", _raw_payload("KMNOUSDT", 1.23)
        )
        await collector._on_ticker_update(
            "OLDUSDT", _raw_payload("OLDUSDT", 99.0)
        )

        # Simulate rediscovery: only ACTUSDT and KMNOUSDT are still active.
        async def fake_get_active():
            return {"ACTUSDT", "KMNOUSDT"}

        collector.get_active_symbols = fake_get_active

        await collector.restart()

        assert "OLDUSDT" not in collector.get_all_last_known_ticks()
        assert "ACTUSDT" in collector.get_all_last_known_ticks()
        assert "KMNOUSDT" in collector.get_all_last_known_ticks()

    @pytest.mark.asyncio
    async def test_restart_also_clears_last_tick_per_symbol(
        self, collector
    ):
        """The "27m ago" diagnostic must drop removed symbols too."""
        collector.symbols = ["ACTUSDT", "OLDUSDT"]
        collector.is_running = False
        await collector._on_ticker_update(
            "ACTUSDT", _raw_payload("ACTUSDT", 0.0105)
        )
        await collector._on_ticker_update(
            "OLDUSDT", _raw_payload("OLDUSDT", 99.0)
        )
        assert "OLDUSDT" in collector._last_tick_per_symbol
        assert "ACTUSDT" in collector._last_tick_per_symbol

        async def fake_get_active():
            return {"ACTUSDT"}

        collector.get_active_symbols = fake_get_active
        await collector.restart()

        assert "OLDUSDT" not in collector._last_tick_per_symbol
        assert "ACTUSDT" in collector._last_tick_per_symbol

        # The metrics surface also drops the stale entry: a removed
        # symbol is no longer in ``self.symbols`` so it doesn't appear
        # in the metrics output at all.
        metrics = collector.get_metrics()
        assert "OLDUSDT" not in metrics["last_tick_per_symbol"]
        assert metrics["last_tick_per_symbol"]["ACTUSDT"] is not None

    @pytest.mark.asyncio
    async def test_restart_keeps_cache_when_nothing_changed(
        self, collector
    ):
        collector.symbols = ["ACTUSDT"]
        collector.is_running = False
        await collector._on_ticker_update(
            "ACTUSDT", _raw_payload("ACTUSDT", 0.0105)
        )

        async def fake_get_active():
            return {"ACTUSDT"}

        collector.get_active_symbols = fake_get_active
        await collector.restart()

        assert collector.get_last_known_tick("ACTUSDT") is not None


# ===========================================================================
# TickerHeartbeatJob
# ===========================================================================


def _make_heartbeat_job(collector, publisher, **overrides):
    return TickerHeartbeatJob(
        collector=collector,
        publisher=publisher,
        stream_prefix=overrides.get("stream_prefix", "market_data"),
        interval_sec=overrides.get("interval_sec", 1.0),
    )


class TestTickerHeartbeatJob:
    @pytest.mark.asyncio
    async def test_publishes_one_message_per_cached_symbol(
        self, collector, publisher
    ):
        """One tick = two publishes (per-symbol + unified)."""
        collector.symbols = ["ACTUSDT", "KMNOUSDT"]
        collector.is_running = True
        await collector._on_ticker_update(
            "ACTUSDT", _raw_payload("ACTUSDT", 0.0105)
        )
        await collector._on_ticker_update(
            "KMNOUSDT", _raw_payload("KMNOUSDT", 1.23)
        )

        publisher.publish.reset_mock()
        job = _make_heartbeat_job(collector, publisher)
        await job.run()

        # 2 symbols × 2 streams = 4 publishes
        assert publisher.publish.await_count == 4
        keys = [c.args[0] for c in publisher.publish.await_args_list]
        assert keys.count("market_data:ACTUSDT") == 1
        assert keys.count("market_data:KMNOUSDT") == 1
        assert keys.count("market_data:all") == 2

    @pytest.mark.asyncio
    async def test_skips_when_cache_is_empty(self, collector, publisher):
        """No fabricated price: never-seen symbols are not published."""
        job = _make_heartbeat_job(collector, publisher)
        await job.run()

        publisher.publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_continues_when_one_symbol_fails(
        self, collector, publisher
    ):
        """A bad symbol must not stop the rest of the heartbeat."""
        collector.symbols = ["ACTUSDT", "KMNOUSDT"]
        collector.is_running = True
        await collector._on_ticker_update(
            "ACTUSDT", _raw_payload("ACTUSDT", 0.0105)
        )
        await collector._on_ticker_update(
            "KMNOUSDT", _raw_payload("KMNOUSDT", 1.23)
        )

        failed_streams: list = []
        succeeded_streams: list = []

        async def flaky_publish(stream, payload):
            if stream == "market_data:ACTUSDT":
                failed_streams.append(stream)
                raise RuntimeError("redis blip")
            succeeded_streams.append(stream)
            return None

        publisher.publish.side_effect = flaky_publish
        job = _make_heartbeat_job(collector, publisher)
        # Must not raise.
        await job.run()

        # ACTUSDT's per-sym publish failed; the job continued to KMNOUSDT
        # which published to both per-sym and unified streams.
        assert failed_streams == ["market_data:ACTUSDT"]
        assert "market_data:KMNOUSDT" in succeeded_streams
        assert "market_data:all" in succeeded_streams

    @pytest.mark.asyncio
    async def test_swallows_cache_read_errors(self, publisher):
        """A failing cache read must not crash the job."""
        collector = MagicMock()
        collector.get_all_last_known_ticks = MagicMock(
            side_effect=RuntimeError("cache unavailable")
        )
        job = _make_heartbeat_job(collector, publisher)
        await job.run()
        publisher.publish.assert_not_awaited()


# ===========================================================================
# Prefetch on start (T-030)
# ===========================================================================


def _book_ticker_payload(*symbols_prices):
    """Build a fake Binance bookTicker REST response (snake_case keys)."""
    return [
        {
            "symbol": sym,
            "bid_price": str(price),
            "bid_qty": "1.0",
            "ask_price": str(price + 0.01),
            "ask_qty": "1.0",
            "time": 1700000000000,
        }
        for sym, price in symbols_prices
    ]


class TestPrefetchLastTickers:
    """prefetch_last_tickers seeds the cache from a single REST call."""

    @pytest.mark.asyncio
    async def test_populates_cache_from_rest_response(self, collector):
        rest_client = MagicMock()
        rest_client.fetch_book_tickers = AsyncMock(
            return_value=_book_ticker_payload(
                ("BTCUSDT", 65000.0),
                ("ACTUSDT", 0.0105),
            )
        )
        collector.rest_client = rest_client
        collector.symbols = ["BTCUSDT", "ACTUSDT"]

        count = await collector.prefetch_last_tickers()

        assert count == 2
        btc = collector.get_last_known_tick("BTCUSDT")
        act = collector.get_last_known_tick("ACTUSDT")
        assert btc is not None
        assert btc.bid == 65000.0
        assert btc.ask == 65000.01
        assert btc.price == pytest.approx(65000.005)
        assert act is not None
        assert act.bid == 0.0105
        assert act.ask == 0.0205

    @pytest.mark.asyncio
    async def test_returns_zero_when_rest_client_is_none(self, collector):
        collector.rest_client = None
        collector.symbols = ["BTCUSDT"]
        assert await collector.prefetch_last_tickers() == 0
        assert collector.get_last_known_tick("BTCUSDT") is None

    @pytest.mark.asyncio
    async def test_returns_zero_when_no_symbols(self, collector):
        rest_client = MagicMock()
        rest_client.fetch_book_tickers = AsyncMock(return_value=[])
        collector.rest_client = rest_client
        collector.symbols = []

        assert await collector.prefetch_last_tickers() == 0
        rest_client.fetch_book_tickers.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_skips_symbols_absent_from_response(self, collector):
        """If the REST response doesn't include an active symbol, skip it."""
        rest_client = MagicMock()
        rest_client.fetch_book_tickers = AsyncMock(
            return_value=_book_ticker_payload(("BTCUSDT", 65000.0))
        )
        collector.rest_client = rest_client
        collector.symbols = ["BTCUSDT", "ACTUSDT"]

        count = await collector.prefetch_last_tickers()

        assert count == 1
        assert collector.get_last_known_tick("ACTUSDT") is None
        assert collector.get_last_known_tick("BTCUSDT") is not None

    @pytest.mark.asyncio
    async def test_swallows_rest_fetch_error(self, collector):
        """A failing REST call must not raise; the WS still starts cleanly."""
        rest_client = MagicMock()
        rest_client.fetch_book_tickers = AsyncMock(
            side_effect=RuntimeError("binance is down")
        )
        collector.rest_client = rest_client
        collector.symbols = ["BTCUSDT"]

        assert await collector.prefetch_last_tickers() == 0
        assert collector.get_last_known_tick("BTCUSDT") is None

    @pytest.mark.asyncio
    async def test_skips_entries_with_zero_prices(self, collector):
        """Defensive: skip entries that are clearly empty / malformed."""
        rest_client = MagicMock()
        rest_client.fetch_book_tickers = AsyncMock(
            return_value=[
                {
                    "symbol": "BTCUSDT",
                    "bid_price": "0",
                    "ask_price": "0",
                    "bid_qty": "0",
                    "ask_qty": "0",
                    "time": 0,
                },
                {
                    "symbol": "ETHUSDT",
                    "bid_price": "3000",
                    "ask_price": "3000.5",
                    "bid_qty": "1.0",
                    "ask_qty": "1.0",
                    "time": 1700000000000,
                },
            ]
        )
        collector.rest_client = rest_client
        collector.symbols = ["BTCUSDT", "ETHUSDT"]

        count = await collector.prefetch_last_tickers()

        assert count == 1
        assert collector.get_last_known_tick("BTCUSDT") is None
        assert collector.get_last_known_tick("ETHUSDT") is not None


class TestStartCallsPrefetch:
    """start() must warm the cache via prefetch before subscribing the WS."""

    @pytest.mark.asyncio
    async def test_start_invokes_prefetch_before_ws(self):
        """Prefetch is awaited, then the WS task is created."""
        collector = MagicMock()
        collector.is_running = False
        collector.symbols = ["BTCUSDT"]
        collector.prefetch_last_tickers = AsyncMock(return_value=1)
        collector._ws_task = None

        real = MarketDataCollector.__new__(MarketDataCollector)
        real.config = MarketCollectorConfig(prefetch_tickers_on_start=True)
        real.symbols = ["BTCUSDT"]
        real.is_running = False
        real._ws_task = None
        real.metrics = MagicMock()
        real.exchange_client = MagicMock()
        real.exchange_client.watch_ticker = AsyncMock()
        real.prefetch_last_tickers = AsyncMock(return_value=1)
        real._evict_stale_cache_symbols = MagicMock()

        await real.start()

        real.prefetch_last_tickers.assert_awaited_once()
        real.exchange_client.watch_ticker.assert_called_once()
        assert real.is_running is True

    @pytest.mark.asyncio
    async def test_start_swallows_slow_prefetch(self):
        """A pre-fetch that exceeds 5s must not block start()."""
        import asyncio

        real = MarketDataCollector.__new__(MarketDataCollector)
        real.config = MarketCollectorConfig(prefetch_tickers_on_start=True)
        real.symbols = ["BTCUSDT"]
        real.is_running = False
        real._ws_task = None
        real.metrics = MagicMock()
        real.exchange_client = MagicMock()
        real.exchange_client.watch_ticker = AsyncMock()
        real.metrics.connection_state = ""

        async def slow_prefetch():
            await asyncio.sleep(10.0)
            return 1

        real.prefetch_last_tickers = slow_prefetch
        real._evict_stale_cache_symbols = MagicMock()

        await real.start()

        real.exchange_client.watch_ticker.assert_called_once()
        assert real.is_running is True

    @pytest.mark.asyncio
    async def test_start_skips_prefetch_when_disabled(self):
        real = MarketDataCollector.__new__(MarketDataCollector)
        real.config = MarketCollectorConfig(prefetch_tickers_on_start=False)
        real.symbols = ["BTCUSDT"]
        real.is_running = False
        real._ws_task = None
        real.metrics = MagicMock()
        real.exchange_client = MagicMock()
        real.exchange_client.watch_ticker = AsyncMock()
        real.metrics.connection_state = ""
        real.prefetch_last_tickers = AsyncMock()
        real._evict_stale_cache_symbols = MagicMock()

        await real.start()

        real.prefetch_last_tickers.assert_not_awaited()
        real.exchange_client.watch_ticker.assert_called_once()
