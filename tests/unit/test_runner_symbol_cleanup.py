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

        # Mock market collector
        runner.market_collector = AsyncMock()
        runner.market_collector.symbols = []
        runner.market_collector.on_symbols_added = AsyncMock()
        runner.market_collector.on_symbols_removed = AsyncMock()
        runner.market_collector.start = AsyncMock()
        runner.market_collector.restart = AsyncMock()

        # Mock risk manager
        runner.risk_manager = AsyncMock()
        runner.risk_manager.on_symbols_added = AsyncMock()
        runner.risk_manager.on_symbols_removed = AsyncMock()
        runner.risk_manager.consumer = MagicMock()
        runner.risk_manager.consumer.register_callback = MagicMock()
        runner.risk_manager.start_listening = MagicMock()

        # Mock strategies
        runner.strategies = {}

        # Mock trade manager
        runner.trade_manager = MagicMock()
        runner.trade_manager.start_listening = MagicMock()
        runner.trade_manager.consumer = MagicMock()
        runner.trade_manager.consumer.register_callback = MagicMock()
        runner.trade_manager.on_trade_signal = AsyncMock()

        # Mock risk manager config
        rm_config = MagicMock()
        rm_config.symbols = ["BTCUSDT", "ETHUSDT"]
        rm_config.stream_prefix = "market_data"
        runner.risk_manager.config = rm_config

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
async def test_bootstrap_starts_collector_and_restarts(mock_runner):
    """Runner._bootstrap() should restart market_collector.

    Note: since the "fix collector" refactor (commit aa8d21c),
    ``_bootstrap`` only calls ``market_collector.restart()`` directly.
    The initial ``start()`` is triggered transitively via
    ``restart()`` → ``update_symbols()`` → ``start()`` when the
    discovered symbol set is non-empty. With the test's empty
    initial symbol set, the early-return guard in
    ``MarketDataCollector.start()`` (``if not self.symbols: return``)
    prevents the transitive call, so we assert only ``restart()``
    here. The transitive start path is covered by
    ``test_market_collector_rediscovery.py``.
    """
    with patch.object(mock_runner, "_setup", AsyncMock()):
        with patch.object(mock_runner, "_schedule", AsyncMock()):
            await mock_runner._bootstrap()

    mock_runner.market_collector.restart.assert_called_once()


@pytest.mark.asyncio
async def test_bootstrap_calls_risk_manager_with_initial_symbols(mock_runner):
    """Runner._bootstrap() should call risk_manager.on_symbols_added directly."""
    mock_runner.market_collector.symbols = ["BTCUSDT", "ETHUSDT"]

    with patch.object(mock_runner, "_setup", AsyncMock()):
        with patch.object(mock_runner, "_schedule", AsyncMock()):
            await mock_runner._bootstrap()

    mock_runner.risk_manager.on_symbols_added.assert_called_once()
    symbols = mock_runner.risk_manager.on_symbols_added.call_args[0][0]
    assert symbols == {"BTCUSDT", "ETHUSDT"}


@pytest.mark.asyncio
async def test_bootstrap_no_handlers_when_empty(mock_runner):
    """When symbol set is empty, no risk_manager handler calls should be made."""
    mock_runner.market_collector.symbols = []

    with patch.object(mock_runner, "_setup", AsyncMock()):
        with patch.object(mock_runner, "_schedule", AsyncMock()):
            await mock_runner._bootstrap()

    mock_runner.risk_manager.on_symbols_added.assert_not_called()


# ============================================================================
# Callback registrations in _setup
# ============================================================================


def test_register_all_callbacks_registers_on_risk_manager(mock_runner):
    """_register_all_callbacks should register unified stream and symbol events.
    """
    from src.runner import Runner

    Runner._register_all_callbacks(mock_runner)

    mock_runner.risk_manager.consumer.register_callback.assert_called()
    calls = mock_runner.risk_manager.consumer.register_callback.call_args_list
    stream_keys = {call[0][0] for call in calls}
    assert "market_data:all" in stream_keys
    assert "symbols:added" in stream_keys
    assert "symbols:removed" in stream_keys


def test_register_all_callbacks_registers_trade_manager(mock_runner):
    """_register_all_callbacks should register trade_manager on-demand stream."""
    from src.runner import Runner

    Runner._register_all_callbacks(mock_runner)

    mock_runner.trade_manager.consumer.register_callback.assert_called_once()
    call = mock_runner.trade_manager.consumer.register_callback.call_args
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
