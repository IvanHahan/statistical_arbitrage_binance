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
        runner.position_monitor = AsyncMock()
        runner.position_monitor.start = AsyncMock()
        runner.position_watcher = AsyncMock()
        runner.position_watcher.start = AsyncMock()

        # Mock strategies
        runner.strategies = {}
        runner.basket_strategy_services = {}

        # Mock trading service
        runner.trading_service = MagicMock()
        runner.trading_service.start = AsyncMock()

        # Mock risk manager config
        pm_config = MagicMock()
        pm_config.symbols = ["BTCUSDT", "ETHUSDT"]
        pm_config.stream_prefix = "market_data"
        runner.position_monitor.config = pm_config

        # Mock config
        runner.config = MagicMock()
        runner.event_bus_service = None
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
async def test_bootstrap_starts_trade_manager_and_position_watcher(mock_runner):
    """Runner._bootstrap() starts trade manager and position watcher."""
    mock_runner.market_collector_controller = MagicMock()
    mock_runner.market_collector_controller.start = AsyncMock()
    with patch.object(mock_runner, "_setup", AsyncMock()):
        with patch.object(mock_runner, "_schedule", AsyncMock()):
            await mock_runner._bootstrap()

    mock_runner.market_collector_service.start.assert_not_called()
    mock_runner.market_collector_controller.start.assert_not_called()
    mock_runner.position_watcher.start.assert_awaited_once()
    mock_runner.trading_service.start.assert_awaited_once()
    mock_runner.position_monitor.start.assert_not_called()


# ============================================================================
# Callback registrations in _setup
# ============================================================================


def test_register_all_callbacks_does_not_wire_basket_consumers(mock_runner):
    """Basket services subscribe on the event bus in their own on_start."""
    from src.runner import Runner

    service = MagicMock()
    mock_runner.basket_strategy_services = {"basket_strategy_3": service}

    Runner._register_all_callbacks(mock_runner)

    service.register_callbacks.assert_not_called()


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
    assert not hasattr(Runner, "_register_market_tick_listeners")
