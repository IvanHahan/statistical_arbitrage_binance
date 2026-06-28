"""Unit tests for MarketDataCollector restart and active-symbol rediscovery."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.market_collector.collector import MarketCollectorConfig, MarketDataCollector
from src.strategies.base_strategy import BaseStrategy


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
    return MarketDataCollector(
        config=config,
        exchange_client=exchange_client,
    )


class TestGetActiveSymbols:
    """Test get_active_symbols unions positions and active strategies."""

    @pytest.mark.asyncio
    async def test_get_active_symbols_from_positions(self, collector):
        """Should return symbols from active positions."""
        pm = AsyncMock()
        pm.get_active_symbols.return_value = ["BTCUSDT", "ETHUSDT"]
        collector.position_manager = pm

        symbols = await collector.get_active_symbols()

        assert symbols == {"BTCUSDT", "ETHUSDT"}

    @pytest.mark.asyncio
    async def test_get_active_symbols_from_strategies(self, collector):
        """Should return symbols from listening strategies."""
        strategy = MagicMock(spec=BaseStrategy)
        strategy.is_listening = True
        strategy.symbols = {"SOLUSDT", "ADAUSDT"}

        collector.strategies = {"test": strategy}

        symbols = await collector.get_active_symbols()

        assert symbols == {"SOLUSDT", "ADAUSDT"}

    @pytest.mark.asyncio
    async def test_get_active_symbols_ignores_paused_strategies(self, collector):
        """Should ignore strategies that are not listening."""
        active_strategy = MagicMock(spec=BaseStrategy)
        active_strategy.is_listening = True
        active_strategy.symbols = {"BTCUSDT"}

        paused_strategy = MagicMock(spec=BaseStrategy)
        paused_strategy.is_listening = False
        paused_strategy.symbols = {"ETHUSDT"}

        collector.strategies = {
            "active": active_strategy,
            "paused": paused_strategy,
        }

        symbols = await collector.get_active_symbols()

        assert symbols == {"BTCUSDT"}

    @pytest.mark.asyncio
    async def test_get_active_symbols_unions_positions_and_strategies(self, collector):
        """Should return union of position symbols and strategy symbols."""
        pm = AsyncMock()
        pm.get_active_symbols.return_value = ["BTCUSDT"]
        collector.position_manager = pm

        strategy = MagicMock(spec=BaseStrategy)
        strategy.is_listening = True
        strategy.symbols = {"ETHUSDT"}

        collector.strategies = {"test": strategy}

        symbols = await collector.get_active_symbols()

        assert symbols == {"BTCUSDT", "ETHUSDT"}

    @pytest.mark.asyncio
    async def test_get_active_symbols_no_deps(self, collector):
        """Should return empty set when no deps are configured."""
        symbols = await collector.get_active_symbols()
        assert symbols == set()


class TestRestart:
    """Test restart rediscovers symbols and updates WS if changed."""

    @pytest.mark.asyncio
    async def test_restart_calls_update_symbols_when_changed(self, collector):
        """restart should call update_symbols when symbol set changes."""
        collector.symbols = ["BTCUSDT"]

        with patch.object(
            collector, "get_active_symbols", return_value={"BTCUSDT", "ETHUSDT"}
        ):
            with patch.object(collector, "update_symbols") as mock_update:
                await collector.restart()

        mock_update.assert_called_once_with(["BTCUSDT", "ETHUSDT"])

    @pytest.mark.asyncio
    async def test_restart_noop_when_unchanged(self, collector):
        """restart should be a no-op when symbols are unchanged."""
        collector.symbols = ["BTCUSDT", "ETHUSDT"]

        with patch.object(
            collector, "get_active_symbols", return_value={"BTCUSDT", "ETHUSDT"}
        ):
            with patch.object(collector, "update_symbols") as mock_update:
                await collector.restart()

        mock_update.assert_not_called()

    @pytest.mark.asyncio
    async def test_restart_handles_empty_to_nonempty(self, collector):
        """restart should update from empty to non-empty symbols."""
        collector.symbols = []

        with patch.object(collector, "get_active_symbols", return_value={"BTCUSDT"}):
            with patch.object(collector, "update_symbols") as mock_update:
                await collector.restart()

        mock_update.assert_called_once_with(["BTCUSDT"])

    @pytest.mark.asyncio
    async def test_restart_handles_nonempty_to_empty(self, collector):
        """restart should update from non-empty to empty symbols."""
        collector.symbols = ["BTCUSDT"]

        with patch.object(collector, "get_active_symbols", return_value=set()):
            with patch.object(collector, "update_symbols") as mock_update:
                await collector.restart()

        mock_update.assert_called_once_with([])


class TestStart:
    """Test MarketDataCollector.start() edge cases."""

    @pytest.mark.asyncio
    async def test_start_skips_when_no_symbols(self, collector, exchange_client):
        """start should not open WebSocket when symbols list is empty."""
        collector.symbols = []
        await collector.start()
        assert collector.is_running is False
        exchange_client.watch_ticker.assert_not_called()

    @pytest.mark.asyncio
    async def test_start_opens_ws_when_symbols_present(
        self, collector, exchange_client
    ):
        """start should open WebSocket when symbols list is non-empty."""
        collector.symbols = ["BTCUSDT"]
        exchange_client.watch_ticker = AsyncMock(return_value=None)
        await collector.start()
        assert collector.is_running is True
        exchange_client.watch_ticker.assert_called_once()


class TestSymbolsProperty:
    """Test that symbols is a direct property, not on config."""

    def test_symbols_empty_by_default(self, collector):
        """symbols should start empty."""
        assert collector.symbols == []

    def test_update_symbols_sets_property(self, collector, exchange_client):
        """update_symbols should set the direct property."""
        exchange_client.close = AsyncMock()
        with patch.object(collector, "start", AsyncMock()):
            collector.symbols = ["OLD"]

            with patch.object(collector, "stop", AsyncMock()):
                import asyncio

                asyncio.run(collector.update_symbols(["BTCUSDT"]))

        assert collector.symbols == ["BTCUSDT"]


class TestUnifiedStreamPublishing:
    """Test that collector publishes to unified stream."""

    @pytest.mark.asyncio
    async def test_publishes_to_unified_stream(self, collector):
        """_on_ticker_update should publish to both per-symbol and unified streams."""
        publisher = AsyncMock()
        collector.publisher = publisher
        collector.config.publish_unified_stream = True

        ticker = {
            "s": "BTCUSDT",
            "b": "50000",
            "a": "50100",
            "B": "10",
            "A": "10",
            "E": 1234567890000,
        }

        await collector._on_ticker_update("BTCUSDT", ticker)

        assert publisher.publish.call_count == 2
        calls = publisher.publish.call_args_list
        stream_keys = {c[0][0] for c in calls}
        assert "market_data:BTCUSDT" in stream_keys
        assert "market_data:all" in stream_keys

    @pytest.mark.asyncio
    async def test_skips_unified_stream_when_disabled(self, collector):
        """_on_ticker_update should not publish to unified stream when disabled."""
        publisher = AsyncMock()
        collector.publisher = publisher
        collector.config.publish_unified_stream = False

        ticker = {
            "s": "BTCUSDT",
            "b": "50000",
            "a": "50100",
            "B": "10",
            "A": "10",
            "E": 1234567890000,
        }

        await collector._on_ticker_update("BTCUSDT", ticker)

        assert publisher.publish.call_count == 1
        calls = publisher.publish.call_args_list
        assert calls[0][0][0] == "market_data:BTCUSDT"
