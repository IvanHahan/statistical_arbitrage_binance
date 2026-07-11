"""Unit tests for market collector restart and active-symbol rediscovery."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.services.market_collector_service import MarketCollectorConfig
from src.strategies.base_strategy import BaseStrategy
from tests.unit.market_collector_helpers import make_market_collector_service


@pytest.fixture
def config():
    return MarketCollectorConfig()


@pytest.fixture
def exchange_client():
    client = MagicMock()
    client.watch_ticker = MagicMock(return_value=AsyncMock())
    return client


@pytest.fixture
def collector(config, exchange_client):
    return make_market_collector_service(
        config=config,
        exchange_ws_client=exchange_client,
    )


class TestGetActiveSymbols:
    @pytest.mark.asyncio
    async def test_get_active_symbols_from_positions(self, collector):
        collector._position_crud.get_symbols_for_active_positions = AsyncMock(
            return_value=["BTCUSDT", "ETHUSDT"]
        )

        symbols = await collector.get_active_symbols()

        assert symbols == {"BTCUSDT", "ETHUSDT"}

    @pytest.mark.asyncio
    async def test_get_active_symbols_from_strategies(self, collector):
        strategy = MagicMock(spec=BaseStrategy)
        strategy.is_listening = True
        strategy.symbols = {"SOLUSDT", "ADAUSDT"}
        collector._strategies = {"test": strategy}

        symbols = await collector.get_active_symbols()

        assert symbols == {"SOLUSDT", "ADAUSDT"}

    @pytest.mark.asyncio
    async def test_get_active_symbols_ignores_paused_strategies(self, collector):
        active_strategy = MagicMock(spec=BaseStrategy)
        active_strategy.is_listening = True
        active_strategy.symbols = {"BTCUSDT"}

        paused_strategy = MagicMock(spec=BaseStrategy)
        paused_strategy.is_listening = False
        paused_strategy.symbols = {"ETHUSDT"}

        collector._strategies = {
            "active": active_strategy,
            "paused": paused_strategy,
        }

        symbols = await collector.get_active_symbols()

        assert symbols == {"BTCUSDT"}

    @pytest.mark.asyncio
    async def test_get_active_symbols_unions_positions_and_strategies(self, collector):
        collector._position_crud.get_symbols_for_active_positions = AsyncMock(
            return_value=["BTCUSDT"]
        )

        strategy = MagicMock(spec=BaseStrategy)
        strategy.is_listening = True
        strategy.symbols = {"ETHUSDT"}
        collector._strategies = {"test": strategy}

        symbols = await collector.get_active_symbols()

        assert symbols == {"BTCUSDT", "ETHUSDT"}

    @pytest.mark.asyncio
    async def test_get_active_symbols_no_deps(self, collector):
        collector._position_crud.get_symbols_for_active_positions = AsyncMock(
            return_value=[]
        )
        collector._strategies = {}

        symbols = await collector.get_active_symbols()

        assert symbols == set()


class TestRestart:
    @pytest.mark.asyncio
    async def test_restart_calls_update_symbols_when_changed(self, collector):
        collector.symbols = ["BTCUSDT"]

        with patch.object(
            collector, "get_active_symbols", return_value={"BTCUSDT", "ETHUSDT"}
        ):
            with patch.object(collector, "update_symbols") as mock_update:
                await collector.restart()

        mock_update.assert_called_once_with(["BTCUSDT", "ETHUSDT"])

    @pytest.mark.asyncio
    async def test_restart_noop_when_unchanged(self, collector):
        collector.symbols = ["BTCUSDT", "ETHUSDT"]

        with patch.object(
            collector, "get_active_symbols", return_value={"BTCUSDT", "ETHUSDT"}
        ):
            with patch.object(collector, "update_symbols") as mock_update:
                await collector.restart()

        mock_update.assert_not_called()

    @pytest.mark.asyncio
    async def test_restart_handles_empty_to_nonempty(self, collector):
        collector.symbols = []

        with patch.object(collector, "get_active_symbols", return_value={"BTCUSDT"}):
            with patch.object(collector, "update_symbols") as mock_update:
                await collector.restart()

        mock_update.assert_called_once_with(["BTCUSDT"])

    @pytest.mark.asyncio
    async def test_restart_handles_nonempty_to_empty(self, collector):
        collector.symbols = ["BTCUSDT"]

        with patch.object(collector, "get_active_symbols", return_value=set()):
            with patch.object(collector, "update_symbols") as mock_update:
                await collector.restart()

        mock_update.assert_called_once_with([])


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

        ticker = {
            "s": "BTCUSDT",
            "b": "50000",
            "a": "50100",
            "B": "10",
            "A": "10",
            "E": 1234567890000,
        }

        await collector._on_ticker_update("BTCUSDT", ticker)

        event_bus.publish.assert_awaited_once()
        assert event_bus.publish.await_args.args[0] == "market_tick"
