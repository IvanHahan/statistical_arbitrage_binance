"""Regression tests for the Position Reconciler wiring in ``Runner``.

Catches the bug where the runner instantiates ``PositionReconcilerJob``
with the ``PortfolioManager`` (which would re-fetch Binance state on
every reconciliation tick and couple the reconciler to the PnL/stats
surface). The correct read path is the ``BasePositionManager`` — see
[ADR-004 § Decision 2](../adrs/adr-004-position-reconciler-policy.md).
"""

from unittest.mock import AsyncMock, MagicMock, patch


def _build_runner_with_mocks(position_manager=None, portfolio_manager=None):
    """Build a Runner-shaped object with all heavy deps stubbed.

    The reconciler wiring is what we are testing, so we let the real
    ``_setup`` run (patching only the things it instantiates) and
    inspect the resulting ``position_reconciler`` and
    ``position_reconciler_scheduler`` attributes.
    """
    pm = (
        position_manager
        if position_manager is not None
        else MagicMock(name="position_manager")
    )
    pf = (
        portfolio_manager
        if portfolio_manager is not None
        else MagicMock(name="portfolio_manager")
    )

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
    # Position reconciler config
    runner.config.position_reconciler = MagicMock()
    runner.config.position_reconciler.enabled = True
    runner.config.position_reconciler.interval_sec = 300
    runner.config.position_reconciler.quantity_tolerance_pct = 0.001
    runner.config.position_reconciler.alert_cooldown_sec = 300

    runner.db = MagicMock()
    runner.redis = MagicMock()
    runner.exchange_client = MagicMock()
    runner.exchange_ws_client = MagicMock()
    runner.scheduler = MagicMock()
    runner.process_pool = MagicMock()

    # Return a factory that captures the kwargs of the constructed job.
    captured: dict = {}

    def fake_job_factory(*args, **kwargs):
        captured.update(kwargs)
        job = MagicMock()
        job.config = MagicMock()
        return job

    def fake_scheduler_factory(*args, **kwargs):
        sched = MagicMock()
        return sched

    pm_factory = patch("src.runner.init_position_manager", MagicMock(return_value=pm))
    pf_factory = patch("src.runner.PortfolioManager", MagicMock(return_value=pf))
    job_factory = patch(
        "src.runner.PositionReconcilerJob", side_effect=fake_job_factory
    )
    sched_factory = patch(
        "src.runner.PositionReconcilerScheduler", side_effect=fake_scheduler_factory
    )

    return (
        runner,
        pm,
        pf,
        captured,
        (
            pm_factory,
            pf_factory,
            job_factory,
            sched_factory,
        ),
    )


def test_runner_wires_position_manager_not_portfolio_manager_to_reconciler():
    """ADR-004 § Decision 2: the reconciler must receive ``BasePositionManager``.

    The factory must receive the *position_manager* (which is the
    ``BasePositionManager``-shaped object the runner instantiated)
    and **not** the portfolio_manager.
    """
    runner, pm, pf, captured, factories = _build_runner_with_mocks()

    pm_factory, pf_factory, job_factory, sched_factory = factories
    with (
        pm_factory,
        pf_factory,
        job_factory,
        sched_factory,
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.MarketDataCollector", MagicMock()),
        patch("src.runner.RiskManager", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.init_trade_manager", MagicMock()),
        patch("src.runner.DiscoveredPairCRUD", MagicMock()),
        patch("src.runner.DiscoveryScheduler", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    assert "position_manager" in captured, (
        "Runner._setup() did not pass position_manager to "
        "PositionReconcilerJob (ADR-004 § Decision 2)"
    )
    assert captured["position_manager"] is pm, (
        "PositionReconcilerJob was passed the wrong object as "
        "position_manager; expected the BasePositionManager-shaped object "
        "but got something else. See ADR-004 § Decision 2."
    )
    assert captured["position_manager"] is not pf, (
        "PositionReconcilerJob was passed the PortfolioManager. "
        "This violates ADR-004 § Decision 2 — the reconciler must read "
        "via BasePositionManager, not PortfolioManager."
    )
    assert "exchange_client" in captured
    assert "config" in captured


def test_runner_assigns_position_reconciler_attributes():
    """After ``_setup``, the reconciler and scheduler attributes are populated."""
    runner, pm, pf, captured, factories = _build_runner_with_mocks()
    pm_factory, pf_factory, job_factory, sched_factory = factories
    with (
        pm_factory,
        pf_factory,
        job_factory,
        sched_factory,
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.MarketDataCollector", MagicMock()),
        patch("src.runner.RiskManager", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.init_trade_manager", MagicMock()),
        patch("src.runner.DiscoveredPairCRUD", MagicMock()),
        patch("src.runner.DiscoveryScheduler", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        import asyncio

        asyncio.run(runner._setup())

    assert runner.position_reconciler is not None
    assert runner.position_reconciler_scheduler is not None


def test_runner_schedule_starts_reconciler_scheduler():
    """``_schedule()`` must call ``position_reconciler_scheduler.start()``."""
    runner, _, _, _, _ = _build_runner_with_mocks()
    runner.scheduler = MagicMock()
    runner.market_collector = MagicMock()
    runner.market_collector.restart = MagicMock()
    runner.position_reconciler_scheduler = MagicMock()
    runner.position_reconciler_scheduler.start = MagicMock()

    with (
        patch.object(runner, "_setup", AsyncMock()),
        patch.object(runner, "_bootstrap", AsyncMock()),
    ):
        import asyncio

        asyncio.run(runner._schedule())

    runner.position_reconciler_scheduler.start.assert_called_once()
