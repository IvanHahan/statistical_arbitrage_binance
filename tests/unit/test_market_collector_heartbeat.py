"""Unit tests for market collector tick publishing and cache behaviour."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.infra.exchange.binance_ws_client import BinanceWebSocketClient
from src.services.event_bus import EventType
from src.services.market_collector_service import MarketCollectorConfig
from tests.unit.market_collector_helpers import make_market_collector_service


def _raw_payload(symbol: str, price: float = 100.0) -> dict:
    return {
        "s": symbol,
        "b": str(price),
        "a": str(price),
        "B": "1.0",
        "A": "1.0",
        "E": int(datetime.now(timezone.utc).timestamp() * 1000),
    }


def _tick(symbol: str, price: float = 100.0):
    return BinanceWebSocketClient.parse_book_ticker(
        symbol, _raw_payload(symbol, price)
    )


@pytest.fixture
def collector():
    event_bus = MagicMock()
    event_bus.publish = AsyncMock()
    exchange_client = MagicMock()
    exchange_client.watch_ticker = AsyncMock()
    service = make_market_collector_service(
        exchange_feed=exchange_client,
        event_bus_service=event_bus,
    )
    return service


class TestCollectorCache:
    @pytest.mark.asyncio
    async def test_reactive_update_populates_cache(self, collector):
        collector.symbols = ["ACTUSDT"]

        await collector._on_ticker_update("ACTUSDT", _tick("ACTUSDT", 0.0105))

        cached = collector.get_last_known_tick("ACTUSDT")
        assert cached is not None
        assert cached.symbol == "ACTUSDT"
        assert cached.price == 0.0105

    @pytest.mark.asyncio
    async def test_reactive_update_publishes_market_tick(self, collector):
        collector.symbols = ["ACTUSDT"]

        await collector._on_ticker_update("ACTUSDT", _tick("ACTUSDT", 0.0105))

        collector._event_bus_service.publish.assert_awaited_once_with(
            EventType.MARKET_TICK,
            {"data": collector.get_last_known_tick("ACTUSDT").model_dump_json()},
        )

    @pytest.mark.asyncio
    async def test_get_all_last_known_ticks_returns_copy(self, collector):
        collector.symbols = ["ACTUSDT", "KMNOUSDT"]

        await collector._on_ticker_update("ACTUSDT", _tick("ACTUSDT", 0.0105))
        await collector._on_ticker_update("KMNOUSDT", _tick("KMNOUSDT", 1.23))

        all_ticks = collector.get_all_last_known_ticks()
        assert set(all_ticks.keys()) == {"ACTUSDT", "KMNOUSDT"}

    def test_get_last_known_tick_returns_none_for_unseen_symbol(self, collector):
        assert collector.get_last_known_tick("NEVERUSDT") is None


class TestPrefetchLastTickers:
    @pytest.mark.asyncio
    async def test_prefetch_per_symbol_when_bulk_empty(self, collector):
        collector._exchange_client.fetch_book_tickers = AsyncMock(return_value=[])
        collector._exchange_client.fetch_book_ticker = AsyncMock(
            return_value={
                "symbol": "ZN",
                "bid_price": 110.25,
                "ask_price": 110.25,
                "bid_qty": 1.0,
                "ask_qty": 1.0,
                "time": 1700000000000,
            }
        )
        collector.symbols = ["ZN"]
        assert await collector.prefetch_last_tickers() == 1
        assert collector.get_last_known_tick("ZN") is not None

    @pytest.mark.asyncio
    async def test_populates_cache_from_rest_response(self, collector):
        collector._exchange_client.fetch_book_tickers = AsyncMock(
            return_value=[
                {
                    "symbol": "BTCUSDT",
                    "bid_price": "65000",
                    "bid_qty": "1.0",
                    "ask_price": "65000.01",
                    "ask_qty": "1.0",
                    "time": 1700000000000,
                }
            ]
        )
        collector.symbols = ["BTCUSDT"]
        assert await collector.prefetch_last_tickers() == 1


class TestStartCallsPrefetch:
    @pytest.mark.asyncio
    async def test_start_invokes_prefetch_and_publishes_before_ws(self):
        exchange_client = MagicMock()
        exchange_client.watch_ticker = AsyncMock()
        event_bus = MagicMock()
        event_bus.publish = AsyncMock()
        service = make_market_collector_service(
            config=MarketCollectorConfig(prefetch_tickers_on_start=True),
            exchange_feed=exchange_client,
            event_bus_service=event_bus,
        )
        service.symbols = ["BTCUSDT"]
        service.prefetch_last_tickers = AsyncMock(return_value=1)
        service._last_known_tick["BTCUSDT"] = MagicMock(
            symbol="BTCUSDT", model_dump_json=MagicMock(return_value="{}")
        )

        await service.start_collection()

        service.prefetch_last_tickers.assert_awaited_once()
        event_bus.publish.assert_awaited()
        exchange_client.watch_ticker.assert_called_once()
        assert service.is_collecting is True
