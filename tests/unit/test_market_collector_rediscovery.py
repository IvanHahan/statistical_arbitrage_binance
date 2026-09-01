"""Unit tests for market collector symbol demand and restart."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.infra.exchange.binance_ws_client import BinanceWebSocketClient
from src.services.market_collector_service import MarketCollectorConfig
from tests.unit.market_collector_helpers import make_market_collector_service


@pytest.fixture
def config():
    return MarketCollectorConfig()


@pytest.fixture
def exchange_client():
    client = MagicMock()
    client.watch_ticker = MagicMock(return_value=AsyncMock())
    client.close = AsyncMock()
    return client


@pytest.fixture
def collector(config, exchange_client):
    return make_market_collector_service(
        config=config,
        exchange_feed=exchange_client,
    )


class TestRestart:
    @pytest.mark.asyncio
    async def test_restart_calls_update_symbols_when_changed(self, collector):
        collector._symbol_demands = {"basket_strategy_3": {"BTCUSDT"}}

        with patch.object(collector, "update_symbols", AsyncMock()) as mock_update:
            await collector.restart()

        mock_update.assert_awaited_once_with(["BTCUSDT"])

    @pytest.mark.asyncio
    async def test_restart_noop_when_unchanged(self, collector):
        collector.symbols = ["BTCUSDT", "ETHUSDT"]
        collector._symbol_demands = {
            "basket_strategy_3": {"BTCUSDT", "ETHUSDT"}
        }

        with patch.object(collector, "update_symbols", AsyncMock()) as mock_update:
            await collector.restart()

        mock_update.assert_not_called()

    @pytest.mark.asyncio
    async def test_restart_unions_multiple_sources(self, collector):
        collector.symbols = []
        collector._symbol_demands = {
            "basket_strategy_3": {"BTCUSDT"},
            "position_monitor": {"ETHUSDT"},
        }

        with patch.object(collector, "update_symbols", AsyncMock()) as mock_update:
            await collector.restart()

        mock_update.assert_awaited_once_with(["BTCUSDT", "ETHUSDT"])

    @pytest.mark.asyncio
    async def test_restart_handles_nonempty_to_empty(self, collector):
        collector.symbols = ["BTCUSDT"]
        collector._symbol_demands = {}

        with patch.object(collector, "update_symbols", AsyncMock()) as mock_update:
            await collector.restart()

        mock_update.assert_awaited_once_with([])


class TestStart:
    @pytest.mark.asyncio
    async def test_start_skips_when_no_symbols(self, collector, exchange_client):
        collector.symbols = []
        await collector.start_collection()
        assert collector.is_collecting is False
        exchange_client.watch_ticker.assert_not_called()

    @pytest.mark.asyncio
    async def test_start_opens_ws_when_symbols_present(
        self, collector, exchange_client
    ):
        collector.symbols = ["BTCUSDT"]
        exchange_client.watch_ticker = AsyncMock(return_value=None)
        await collector.start_collection()
        assert collector.is_collecting is True
        exchange_client.watch_ticker.assert_called_once()


class TestSymbolsProperty:
    def test_symbols_empty_by_default(self, collector):
        assert collector.symbols == []

    def test_update_symbols_sets_property(self, collector, exchange_client):
        exchange_client.close = AsyncMock()
        with patch.object(collector, "start_collection", AsyncMock()):
            collector.symbols = ["OLD"]

            with patch.object(collector, "stop_collection", AsyncMock()):
                import asyncio

                asyncio.run(collector.update_symbols(["BTCUSDT"]))

        assert collector.symbols == ["BTCUSDT"]


class TestMarketTickPublishing:
    @pytest.mark.asyncio
    async def test_publishes_market_tick_event(self, collector):
        event_bus = collector._event_bus_service
        event_bus.publish = AsyncMock()

        ticker = BinanceWebSocketClient.parse_book_ticker(
            "BTCUSDT",
            {
                "s": "BTCUSDT",
                "b": "50000",
                "a": "50100",
                "B": "10",
                "A": "10",
                "E": 1234567890000,
            },
        )

        await collector._on_ticker_update("BTCUSDT", ticker)

        event_bus.publish.assert_awaited_once()
        assert event_bus.publish.await_args.args[0] == "market_tick"
