"""Unit tests for Runner symbol set lifecycle.

Tests that the Runner correctly:
- Bootstraps market collector and risk manager with initial symbols
- Uses _setup / _bootstrap / _schedule lifecycle
- Registers only the expected callbacks (no SymbolRegistry)
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.fixture
def mock_runner():
    """Create a mock Runner for tests."""
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())

        # Mock market collector service
        runner.market_collector_service = MagicMock()
        runner.market_collector_service.start = AsyncMock()

        # Mock risk manager
        runner.risk_manager = AsyncMock()
        runner.risk_manager.consumer = MagicMock()
        runner.risk_manager.consumer.register_callback = MagicMock()
        runner.risk_manager.start_listening = MagicMock()

        # Mock strategies
        runner.strategies = {}
        runner.basket_strategy_services = {}

        # Mock trading service
        runner.trading_service = MagicMock()
        runner.trading_service.start = AsyncMock()
        runner.trading_service.consumer = MagicMock()
        runner.trading_service.consumer.register_callback = MagicMock()
        runner.trading_service.on_trade_signal = AsyncMock()

        # Mock risk manager config
        rm_config = MagicMock()
        rm_config.symbols = ["BTCUSDT", "ETHUSDT"]
        rm_config.stream_prefix = "market_data"
        runner.risk_manager.config = rm_config

        # Mock config
        runner.config = MagicMock()
        runner.event_bus_service = None
        runner._market_tick_listeners = []
        runner.publisher = None
        pt_config = MagicMock()
        pt_config.tick_accumulation_sec = 60
        pt_config.lookback_period = 50
        str_config = MagicMock()
        str_config.price_tracker = pt_config
        runner.config.strategies = {"pairs_strategy": str_config}

        return runner


# ============================================================================
# Lifecycle: _setup, _bootstrap, _schedule
# ============================================================================


@pytest.mark.asyncio
async def test_bootstrap_starts_trade_and_risk_managers(mock_runner):
    """Runner._bootstrap() starts trade/risk managers, not the collector."""
    mock_runner.market_collector_controller = MagicMock()
    mock_runner.market_collector_controller.start = AsyncMock()
    with patch.object(mock_runner, "_setup", AsyncMock()):
        with patch.object(mock_runner, "_schedule", AsyncMock()):
            await mock_runner._bootstrap()

    mock_runner.market_collector_service.start.assert_not_called()
    mock_runner.market_collector_controller.start.assert_not_called()
    mock_runner.risk_manager.start_listening.assert_called_once()
    mock_runner.trading_service.start.assert_awaited_once()


# ============================================================================
# Callback registrations in _setup
# ============================================================================


def test_register_all_callbacks_registers_market_tick_on_event_bus(mock_runner):
    """Risk manager ticks are delivered via MARKET_TICK event-bus listeners."""
    from src.runner import Runner

    mock_runner.event_bus_service = MagicMock()
    mock_runner._market_tick_listeners = []
    mock_runner.publisher = MagicMock()
    mock_runner.publisher.publish = AsyncMock()
    mock_runner.config.market_collector.stream_prefix = "market_data"
    mock_runner.config.market_collector.publish_unified_stream = True

    Runner._register_market_tick_listeners(mock_runner)

    assert mock_runner.event_bus_service.add_listener.call_count == 2
    mock_runner.risk_manager.consumer.register_callback.assert_not_called()


def test_register_all_callbacks_registers_trading_service(mock_runner):
    """_register_all_callbacks should register trading_service on-demand stream."""
    from src.runner import Runner

    Runner._register_all_callbacks(mock_runner)

    mock_runner.trading_service.consumer.register_callback.assert_called_once()
    call = mock_runner.trading_service.consumer.register_callback.call_args
    assert call[0][0] == "trade_on_demand"


def test_register_all_callbacks_no_symbol_registry(mock_runner):
    """_register_all_callbacks should not reference symbol_registry."""
    from src.runner import Runner

    # If the runner still has a symbol_registry attribute, its consumer
    # should not be touched by _register_all_callbacks.
    mock_runner.symbol_registry = MagicMock()
    mock_runner.symbol_registry._consumer = MagicMock()

    Runner._register_all_callbacks(mock_runner)

    mock_runner.symbol_registry._consumer.register_callback.assert_not_called()


# ============================================================================
# Old methods removed
# ============================================================================


def test_old_methods_removed():
    """Old methods should not exist on Runner."""
    from src.runner import Runner

    assert not hasattr(Runner, "_sync_symbols_from_open_positions")
    assert not hasattr(Runner, "_remove_obsolete_symbols")
    assert not hasattr(Runner, "update_strategy_pairs")
