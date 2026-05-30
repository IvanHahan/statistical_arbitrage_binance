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
        runner.symbol_registry.on_discovery_run = AsyncMock()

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

        # Mock config
        runner.config = MagicMock()
        pt_config = MagicMock()
        pt_config.tick_accumulation_sec = 60
        pt_config.lookback_period = 50
        str_config = MagicMock()
        str_config.price_tracker = pt_config
        runner.config.strategies = {"pairs_strategy": str_config}

        # Mock auto scheduler
        runner.auto_scheduler = None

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
    event = mock_runner.market_collector.on_symbols_added.call_args[0][0]
    assert event["symbols"] == {"BTCUSDT", "ETHUSDT"}

    mock_runner.risk_manager.on_symbols_added.assert_called_once()
    event = mock_runner.risk_manager.on_symbols_added.call_args[0][0]
    assert event["symbols"] == {"BTCUSDT", "ETHUSDT"}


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


def test_register_symbol_callbacks_registers_on_market_collector(mock_runner):
    """_register_symbol_callbacks should register on market_collector's symbol_consumer."""
    from src.runner import Runner

    # Make _register_symbol_callbacks callable directly
    Runner._register_symbol_callbacks(mock_runner)

    mock_runner.market_collector.symbol_consumer.register_callback.assert_called()
    calls = mock_runner.market_collector.symbol_consumer.register_callback.call_args_list
    stream_keys = {call[0][0] for call in calls}
    assert "symbols:added" in stream_keys
    assert "symbols:removed" in stream_keys


def test_register_symbol_callbacks_registers_on_risk_manager(mock_runner):
    """_register_symbol_callbacks should register on risk_manager's consumer."""
    from src.runner import Runner

    Runner._register_symbol_callbacks(mock_runner)

    mock_runner.risk_manager.consumer.register_callback.assert_called()
    calls = mock_runner.risk_manager.consumer.register_callback.call_args_list
    stream_keys = {call[0][0] for call in calls}
    assert "symbols:added" in stream_keys
    assert "symbols:removed" in stream_keys


# ============================================================================
# update_strategy_pairs triggers symbol_registry.on_discovery_run
# ============================================================================


@pytest.mark.asyncio
async def test_update_strategy_pairs_calls_on_discovery_run(mock_runner):
    """update_strategy_pairs should call symbol_registry.on_discovery_run()."""
    from src.pair_discovery.models import DiscoveredPair
    from datetime import datetime, timezone

    strategy = MagicMock()
    strategy.update_pairs = AsyncMock()
    strategy.load_historical_data = MagicMock()
    strategy.consumer = MagicMock()
    strategy.consumer.register_callback = MagicMock()
    mock_runner.strategies["pairs_strategy"] = strategy

    pair = DiscoveredPair(
        pair=("BTCUSDT", "ETHUSDT"),
        correlation=0.85,
        adf_pvalue=0.02,
        half_life_hours=5.0,
        current_zscore=2.5,
        hedge_ratio=16.67,
        avg_spread=100.0,
        discovered_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc),
        lookback_days=30,
    )

    with patch.object(mock_runner, "_preload_ohlcv", AsyncMock(return_value={})):
        await mock_runner.update_strategy_pairs("pairs_strategy", [pair])

    mock_runner.symbol_registry.on_discovery_run.assert_called_once()


# ============================================================================
# Old methods removed
# ============================================================================


def test_old_methods_removed():
    """_sync_symbols_from_open_positions and _remove_obsolete_symbols should not exist."""
    from src.runner import Runner

    assert not hasattr(Runner, "_sync_symbols_from_open_positions")
    assert not hasattr(Runner, "_remove_obsolete_symbols")
