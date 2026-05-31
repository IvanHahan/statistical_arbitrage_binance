"""Unit tests for Runner SymbolRegistry integration.

Tests that the Runner correctly:
- Calls symbol_registry.build() at startup
- Calls component handlers directly for bootstrap
- Uses _setup / _bootstrap / _schedule lifecycle
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.symbol_registry.registry import SymbolRegistry


@pytest.fixture
def mock_runner():
    """Create a mock Runner with SymbolRegistry for tests."""
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())

        # Mock symbol registry
        runner.symbol_registry = AsyncMock()
        runner.symbol_registry.build = AsyncMock()
        runner.symbol_registry.get_symbols = MagicMock(return_value=set())
        runner.symbol_registry.on_discovery_completed = AsyncMock()

        # Mock market collector
        runner.market_collector = AsyncMock()
        runner.market_collector.on_symbols_added = AsyncMock()
        runner.market_collector.on_symbols_removed = AsyncMock()
        runner.market_collector.symbol_consumer = MagicMock()
        runner.market_collector.symbol_consumer.register_callback = MagicMock()

        # Mock risk manager
        runner.risk_manager = AsyncMock()
        runner.risk_manager.on_symbols_added = AsyncMock()
        runner.risk_manager.on_symbols_removed = AsyncMock()
        runner.risk_manager.consumer = MagicMock()
        runner.risk_manager.consumer.register_callback = MagicMock()

        # Mock strategies
        runner.strategies = {}

        # Mock trade manager
        runner.trade_manager = MagicMock()
        runner.trade_manager.start_listening = MagicMock()
        runner.trade_manager.consumer = MagicMock()
        runner.trade_manager.consumer.register_callback = MagicMock()
        runner.trade_manager.on_trade_signal = AsyncMock()

        # Mock symbol registry consumer
        runner.symbol_registry._consumer = MagicMock()
        runner.symbol_registry._consumer.register_callback = MagicMock()

        # Mock risk manager config
        rm_config = MagicMock()
        rm_config.symbols = ["BTCUSDT", "ETHUSDT"]
        rm_config.stream_prefix = "market_data"
        runner.risk_manager.config = rm_config
        runner.risk_manager.set_tick_subscriber = MagicMock()
        runner.risk_manager.tick_subscriber = None

        # Mock config
        runner.config = MagicMock()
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
async def test_setup_calls_symbol_registry_build(mock_runner):
    """Runner._bootstrap() should call symbol_registry.build()."""
    with patch.object(mock_runner, "_setup", AsyncMock()):
        with patch.object(mock_runner, "_schedule", AsyncMock()):
            await mock_runner._bootstrap()

    mock_runner.symbol_registry.build.assert_called_once()


@pytest.mark.asyncio
async def test_bootstrap_calls_handlers_directly(mock_runner):
    """Runner._bootstrap() should call component handlers directly with initial set."""
    mock_runner.symbol_registry.get_symbols.return_value = {"BTCUSDT", "ETHUSDT"}

    with patch.object(mock_runner, "_setup", AsyncMock()):
        with patch.object(mock_runner, "_schedule", AsyncMock()):
            with patch.object(mock_runner.market_collector, "start", AsyncMock()):
                await mock_runner._bootstrap()

    mock_runner.market_collector.on_symbols_added.assert_called_once()
    symbols = mock_runner.market_collector.on_symbols_added.call_args[0][0]
    assert symbols == {"BTCUSDT", "ETHUSDT"}

    mock_runner.risk_manager.on_symbols_added.assert_called_once()
    symbols = mock_runner.risk_manager.on_symbols_added.call_args[0][0]
    assert symbols == {"BTCUSDT", "ETHUSDT"}


@pytest.mark.asyncio
async def test_bootstrap_no_handlers_when_empty(mock_runner):
    """When symbol set is empty, no handler calls should be made."""
    mock_runner.symbol_registry.get_symbols.return_value = set()

    with patch.object(mock_runner, "_setup", AsyncMock()):
        with patch.object(mock_runner, "_schedule", AsyncMock()):
            with patch.object(mock_runner.market_collector, "start", AsyncMock()):
                await mock_runner._bootstrap()

    mock_runner.market_collector.on_symbols_added.assert_not_called()
    mock_runner.risk_manager.on_symbols_added.assert_not_called()


# ============================================================================
# Callback registrations in _setup
# ============================================================================


def test_register_all_callbacks_registers_on_market_collector(mock_runner):
    """_register_all_callbacks should register on market_collector's symbol_consumer."""
    from src.runner import Runner

    Runner._register_all_callbacks(mock_runner)

    mock_runner.market_collector.symbol_consumer.register_callback.assert_called()
    calls = mock_runner.market_collector.symbol_consumer.register_callback.call_args_list
    stream_keys = {call[0][0] for call in calls}
    assert "symbols:added" in stream_keys
    assert "symbols:removed" in stream_keys


def test_register_all_callbacks_registers_on_risk_manager(mock_runner):
    """_register_all_callbacks should register symbol events and inject subscriber."""
    from src.runner import Runner

    Runner._register_all_callbacks(mock_runner)

    # Symbol events are registered
    mock_runner.risk_manager.consumer.register_callback.assert_called()
    calls = mock_runner.risk_manager.consumer.register_callback.call_args_list
    stream_keys = {call[0][0] for call in calls}
    assert "symbols:added" in stream_keys
    assert "symbols:removed" in stream_keys

    # TickSubscriber injected
    mock_runner.risk_manager.set_tick_subscriber.assert_called_once()


def test_register_all_callbacks_registers_trade_manager(mock_runner):
    """_register_all_callbacks should register trade_manager on-demand stream."""
    from src.runner import Runner

    Runner._register_all_callbacks(mock_runner)

    mock_runner.trade_manager.consumer.register_callback.assert_called_once()
    call = mock_runner.trade_manager.consumer.register_callback.call_args
    assert call[0][0] == "trade_on_demand"


def test_register_all_callbacks_registers_symbol_registry(mock_runner):
    """_register_all_callbacks should register symbol_registry on executed_trades and discovery:completed."""
    from src.runner import Runner

    Runner._register_all_callbacks(mock_runner)

    calls = mock_runner.symbol_registry._consumer.register_callback.call_args_list
    stream_keys = {call[0][0] for call in calls}
    assert "executed_trades" in stream_keys
    assert "discovery:completed" in stream_keys


# ============================================================================
# Old methods removed
# ============================================================================


def test_old_methods_removed():
    """Old methods should not exist on Runner."""
    from src.runner import Runner

    assert not hasattr(Runner, "_sync_symbols_from_open_positions")
    assert not hasattr(Runner, "_remove_obsolete_symbols")
    assert not hasattr(Runner, "update_strategy_pairs")
    assert not hasattr(Runner, "discover_pairs")
