"""Regression tests for MarketDataCollector wiring in Runner.

Catches the bug where the runner instantiated ``MarketDataCollector``
without a ``symbol_consumer``, so the market collector never received
``symbols:added`` / ``symbols:removed`` events from ``SymbolRegistry``
after a pair-discovery run.
"""

from unittest.mock import AsyncMock, MagicMock, patch


def _build_runner_with_mocks():
    """Build a Runner-shaped object with all heavy deps stubbed.

    Returns a Runner instance created by bypassing ``__init__`` and
    populating only the attributes ``_setup()`` touches, so we can
    inspect how ``MarketDataCollector`` is wired.
    """
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())

    runner.config = MagicMock()
    runner.config.market_collector = MagicMock()
    runner.config.market_collector.rediscover_interval_sec = 300
    runner.config.position_manager = MagicMock()
    runner.config.risk_manager = MagicMock()
    runner.config.execution = MagicMock()
    runner.config.trade_manager = MagicMock()
    runner.config.binance = MagicMock()
    runner.config.binance_rest = MagicMock()
    runner.config.database = MagicMock()
    runner.config.redis = MagicMock()
    runner.config.strategies = {}

    runner.db = MagicMock()
    runner.redis = MagicMock()
    runner.exchange_client = MagicMock()
    runner.exchange_ws_client = MagicMock()
    runner.scheduler = MagicMock()
    runner.process_pool = MagicMock()

    return runner


def test_market_collector_built_with_symbol_consumer():
    """``Runner._setup`` must pass a non-None ``symbol_consumer`` to the collector.

    Regression: previously the runner instantiated
    ``MarketDataCollector(config, ws, publisher)`` with no symbol consumer,
    so ``_register_all_callbacks`` silently skipped the
    ``symbols:added``/``symbols:removed`` registrations and the collector
    never updated its WebSocket subscription when pair discovery ran.
    """
    runner = _build_runner_with_mocks()

    captured_kwargs: dict = {}

    def fake_collector_factory(*args, **kwargs):
        captured_kwargs.update(kwargs)
        collector = MagicMock()
        collector.symbol_consumer = kwargs.get("symbol_consumer")
        collector.config = MagicMock()
        return collector

    with (
        patch("src.runner.MarketDataCollector", side_effect=fake_collector_factory),
        patch("src.runner.init_position_manager", MagicMock()),
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.RiskManager", MagicMock()),
        patch("src.runner.SymbolRegistry", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.init_trade_manager", MagicMock()),
        patch("src.runner.PortfolioManager", MagicMock()),
        patch("src.runner.DiscoveredPairCRUD", MagicMock()),
        patch("src.runner.DiscoveryScheduler", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    assert (
        "symbol_consumer" in captured_kwargs
    ), "Runner._setup() did not pass a symbol_consumer to MarketDataCollector"
    assert captured_kwargs["symbol_consumer"] is not None, (
        "Runner._setup() passed symbol_consumer=None; "
        "MarketDataCollector will never receive symbols:added/removed events"
    )
    assert (
        "position_manager" in captured_kwargs
    ), "Runner._setup() did not pass position_manager to MarketDataCollector"
    assert (
        "strategies" in captured_kwargs
    ), "Runner._setup() did not pass strategies to MarketDataCollector"


def test_market_collector_start_listening_started_in_bootstrap():
    """``Runner._bootstrap`` must call ``market_collector.start_listening()``.

    Without this, the registered callbacks sit idle and no symbol events
    ever reach the collector.
    """
    runner = _build_runner_with_mocks()

    runner.symbol_registry = MagicMock()
    runner.symbol_registry.build = AsyncMock()
    runner.symbol_registry.get_symbols = MagicMock(return_value=set())

    runner.market_collector = MagicMock()
    runner.market_collector.on_symbols_added = AsyncMock()
    runner.market_collector.on_symbols_removed = AsyncMock()
    runner.market_collector.start = AsyncMock()
    runner.market_collector.restart = AsyncMock()
    runner.market_collector.start_listening = MagicMock()

    runner.risk_manager = MagicMock()
    runner.risk_manager.on_symbols_added = AsyncMock()
    runner.risk_manager.start_listening = MagicMock()

    runner.trade_manager = MagicMock()
    runner.trade_manager.start_listening = MagicMock()

    runner.symbol_registry.start_listening = MagicMock()

    runner.strategies = {}

    with (
        patch.object(runner, "_setup", AsyncMock()),
        patch.object(runner, "_schedule", AsyncMock()),
    ):
        import asyncio

        asyncio.run(runner._bootstrap())

    runner.market_collector.start_listening.assert_called_once()
    runner.market_collector.restart.assert_called_once()


def test_market_collector_restart_scheduled():
    """``Runner._schedule`` must register the collector restart job."""
    runner = _build_runner_with_mocks()

    runner.market_collector = MagicMock()
    runner.market_collector.restart = MagicMock()

    with (
        patch.object(runner, "_setup", AsyncMock()),
        patch.object(runner, "_bootstrap", AsyncMock()),
    ):
        import asyncio

        asyncio.run(runner._schedule())

    runner.scheduler.add_job.assert_called_once()
    call_args = runner.scheduler.add_job.call_args
    assert call_args[0][0] == runner.market_collector.restart
    assert call_args[1]["id"] == "market_collector_restart"


def test_market_collector_stop_listening_called_in_stop_services():
    """``Runner.stop_services`` must call ``market_collector.stop_listening()``."""
    runner = _build_runner_with_mocks()

    runner.market_collector = MagicMock()
    runner.market_collector.stop = MagicMock()
    runner.market_collector.stop_listening = MagicMock()
    runner.risk_manager = MagicMock()
    runner.risk_manager.stop_listening = MagicMock()
    runner.trade_manager = MagicMock()
    runner.trade_manager.stop_listening = MagicMock()
    runner.symbol_registry = MagicMock()
    runner.symbol_registry.stop_listening = MagicMock()

    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        Runner.stop_services = Runner.stop_services
    import asyncio

    asyncio.run(runner.stop_services())

    runner.market_collector.stop_listening.assert_called_once()
