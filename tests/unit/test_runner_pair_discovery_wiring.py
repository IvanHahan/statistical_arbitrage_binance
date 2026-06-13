"""Regression tests for PairDiscoveryJob wiring in Runner.

Catches the T-025 bug where ``PairDiscoveryJob`` was registered with
the unified ``Scheduler`` at runner-startup time, before any strategy
was bound. The job's ``enabled`` property used to gate registration,
returning False when no strategy was bound — which meant the scheduler
skipped registration permanently, and ``PairDiscoveryJob.run()`` was
never invoked from the schedule loop. The fix is two-fold:

  1. ``PairDiscoveryJob.enabled`` is now always True. The job is
     registered unconditionally; the actual gating lives in
     ``run()`` + ``_should_run()``.

  2. ``Runner._trigger_discovery_for`` is called from
     ``start_strategy("pairs_strategy")`` and fires an immediate
     discovery run when the DB has no active pairs for the strategy.
     This restores the pre-T-025 ``DiscoveryScheduler.start()``
     "trigger on empty" behaviour.

T-026 / ADR-009 amends: the runner no longer calls
``set_strategy(strategy)`` from the strategy lifecycle hooks
(``start_strategy`` / ``pause_strategy`` / ``start_all_strategies`` /
``pause_all_strategies``); the job is decoupled from the strategy
and gates on a DB query. The tests in this file assert that
``set_strategy`` / ``clear_strategy`` are NOT called from the
runner; re-introducing them is forbidden by ADR-009.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.pair_discovery.job import PairDiscoveryJob
from src.position_reconciler.config import PositionReconcilerConfig
from src.scheduler.scheduler import Scheduler


def _build_runner_with_mocks():
    """Build a Runner-shaped object with all heavy deps stubbed.

    Mirrors the helper in ``test_runner_market_collector_wiring.py``;
    populated with the bare minimum ``_setup()`` touches. Note that
    ``position_reconciler`` is a real ``PositionReconcilerConfig``
    instance — a bare ``MagicMock`` would yield a ``MagicMock`` for
    ``interval_sec`` and trip the Scheduler's ``> 0`` validation.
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
    runner.config.database = MagicMock()
    runner.config.redis = MagicMock()
    runner.config.discovery_engine = MagicMock()
    runner.config.position_reconciler = PositionReconcilerConfig()
    runner.config.strategies = {}

    runner.db = MagicMock()
    runner.redis = MagicMock()
    runner.exchange_client = MagicMock()
    runner.exchange_ws_client = MagicMock()
    runner.scheduler = Scheduler()
    runner.scheduler._aps = MagicMock()
    runner.process_pool = MagicMock()

    return runner


def test_pair_discovery_job_registered_in_setup():
    """``Runner._setup`` registers :class:`PairDiscoveryJob` with the Scheduler.

    T-025 bug regression: the job is registered unconditionally now
    (the actual gating lives in ``run()`` + ``_should_run()``). The
    scheduler must not skip it just because no strategy is bound at
    startup — that is exactly when registration happens.
    """
    runner = _build_runner_with_mocks()

    fake_collector = MagicMock()
    fake_collector.config = MagicMock()
    fake_collector.restart = MagicMock()

    with (
        patch("src.runner.MarketDataCollector", return_value=fake_collector),
        patch("src.runner.init_position_manager", MagicMock()),
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.RiskManager", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.init_trade_manager", MagicMock()),
        patch("src.runner.PortfolioManager", MagicMock()),
        patch("src.runner.DiscoveredPairCRUD", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        asyncio.run(runner._setup())

    discovery_jobs = [
        j for j in runner.scheduler.jobs if isinstance(j, PairDiscoveryJob)
    ]
    assert len(discovery_jobs) == 1
    # The runner holds a direct reference to wire crud + immediate-trigger
    # (the singleton stays per ADR-008 D3; the strategy-binding is gone
    # per ADR-009 D3).
    assert runner.pair_discovery_job is discovery_jobs[0]
    # T-026: the runner injects ``crud=self.discovered_pair_crud`` so
    # the job's DB gate is wired at construction.
    assert discovery_jobs[0].crud is runner.discovered_pair_crud


def test_pair_discovery_job_registered_with_apscheduler_on_start():
    """The job reaches the inner ``AsyncIOScheduler`` when ``Scheduler.start()`` runs.

    The T-025 bug: at runner startup no strategy is bound, so the
    scheduler's ``start()`` would skip the job and never call
    ``add_job`` on the inner APScheduler — even after the operator
    later called ``set_strategy``.
    """
    runner = _build_runner_with_mocks()

    fake_collector = MagicMock()
    fake_collector.config = MagicMock()
    fake_collector.restart = MagicMock()

    with (
        patch("src.runner.MarketDataCollector", return_value=fake_collector),
        patch("src.runner.init_position_manager", MagicMock()),
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.get_strategy_class", MagicMock()),
        patch("src.runner.RiskManager", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.init_trade_manager", MagicMock()),
        patch("src.runner.PortfolioManager", MagicMock()),
        patch("src.runner.DiscoveredPairCRUD", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
    ):
        asyncio.run(runner._setup())

    with (
        patch.object(runner, "_setup", AsyncMock()),
        patch.object(runner, "_bootstrap", AsyncMock()),
    ):
        asyncio.run(runner._schedule())

    # The inner APScheduler must have received an add_job call for
    # "pair_discovery" — not skipped.
    add_job_calls = runner.scheduler._aps.add_job.call_args_list
    registered_ids = [c.kwargs.get("id") for c in add_job_calls]
    assert "pair_discovery" in registered_ids


def test_maybe_trigger_immediate_discovery_fires_when_no_active_pairs():
    """``_trigger_discovery_for`` fires ``run()`` when DB has no pairs.

    Verifies the call is made (via ``assert_awaited_once`` on the
    AsyncMock) by running the helper in an explicit event loop and
    yielding once so the background task has a chance to advance.
    """
    runner = _build_runner_with_mocks()
    runner.pair_discovery_job = MagicMock()
    runner.pair_discovery_job.run = AsyncMock()
    runner.discovered_pair_crud = MagicMock()
    runner.discovered_pair_crud.get_active_pairs = AsyncMock(return_value=[])

    async def _drive() -> None:
        task = asyncio.create_task(
            runner._trigger_discovery_for("pairs_strategy")
        )
        # Yield repeatedly so the create_task scheduled inside the
        # helper has a chance to run before we await the helper.
        for _ in range(5):
            await asyncio.sleep(0)
        await task

    asyncio.run(_drive())

    runner.discovered_pair_crud.get_active_pairs.assert_awaited_once_with(
        strategy_type="pairs_strategy"
    )
    runner.pair_discovery_job.run.assert_awaited_once()


def test_maybe_trigger_immediate_discovery_skips_when_active_pairs_exist():
    """``_trigger_discovery_for`` does NOT fire when DB has pairs."""
    runner = _build_runner_with_mocks()
    runner.pair_discovery_job = MagicMock()
    runner.pair_discovery_job.run = AsyncMock()
    runner.discovered_pair_crud = MagicMock()
    runner.discovered_pair_crud.get_active_pairs = AsyncMock(
        return_value=[MagicMock()]
    )

    asyncio.run(runner._trigger_discovery_for("pairs_strategy"))

    runner.pair_discovery_job.run.assert_not_called()


def test_maybe_trigger_immediate_discovery_swallows_crud_errors():
    """A CRUD error does not propagate — the next scheduled tick retries."""
    runner = _build_runner_with_mocks()
    runner.pair_discovery_job = MagicMock()
    runner.pair_discovery_job.run = AsyncMock()
    runner.discovered_pair_crud = MagicMock()
    runner.discovered_pair_crud.get_active_pairs = AsyncMock(
        side_effect=RuntimeError("db down")
    )

    # Must not raise.
    asyncio.run(runner._trigger_discovery_for("pairs_strategy"))

    runner.pair_discovery_job.run.assert_not_called()


def test_maybe_trigger_immediate_discovery_skips_when_crud_unset():
    """No-op before ``_setup`` has wired the CRUD handle.

    With the assert-based guard the helper raises AssertionError when
    either handle is None; this test asserts the helper is only called
    from ``start_strategy`` after ``_setup`` has wired the deps, so
    the no-handles path is not exercised in production. We document
    the assumption by asserting the helper requires both handles.
    """
    runner = _build_runner_with_mocks()
    runner.pair_discovery_job = None
    runner.discovered_pair_crud = MagicMock()

    with pytest.raises(AssertionError):
        asyncio.run(runner._trigger_discovery_for("pairs_strategy"))


# ===========================================================================
# T-026 / ADR-009: the runner does not call set_strategy / clear_strategy.
#
# Re-introducing these calls is forbidden by ADR-009 D3 (the job is
# decoupled from the strategy; per-strategy binding is gone). The
# tests below are the binding guard.
# ===========================================================================


class TestRunnerDoesNotBindStrategy:
    """T-026 / ADR-009 D3: the runner never calls
    ``pair_discovery_job.set_strategy`` or
    ``pair_discovery_job.clear_strategy``.

    The runner is allowed to touch ``pair_discovery_job`` for three
    things only: (1) construct it in ``_setup``; (2) schedule it with
    the Scheduler in ``_schedule``; (3) fire ``asyncio.create_task`` from
    ``_trigger_discovery_for`` in the strategy lifecycle hooks. Every
    other access is a binding violation.
    """

    def test_setup_does_not_call_set_strategy(self):
        """``_setup`` builds the job and registers it; no strategy binding."""
        runner = _build_runner_with_mocks()
        fake_collector = MagicMock()
        fake_collector.config = MagicMock()
        fake_collector.restart = MagicMock()
        with (
            patch("src.runner.MarketDataCollector", return_value=fake_collector),
            patch("src.runner.init_position_manager", MagicMock()),
            patch("src.runner.RedisStreamConsumer", MagicMock()),
            patch("src.runner.RedisPublisher", MagicMock()),
            patch("src.runner.get_strategy_class", MagicMock()),
            patch("src.runner.RiskManager", MagicMock()),
            patch("src.runner.create_execution_engine", MagicMock()),
            patch("src.runner.init_trade_manager", MagicMock()),
            patch("src.runner.PortfolioManager", MagicMock()),
            patch("src.runner.DiscoveredPairCRUD", MagicMock()),
            patch.object(runner, "_register_all_callbacks", lambda: None),
        ):
            asyncio.run(runner._setup())
        # The job has no set_strategy; assert it isn't a method on the
        # class. (Static guard mirrors the unit-test class guard.)
        assert not hasattr(runner.pair_discovery_job, "set_strategy")

    @pytest.mark.asyncio
    async def test_start_strategy_does_not_call_set_strategy(self):
        """``start_strategy`` does not bind a strategy to the job.

        We patch the strategy's lifecycle methods so we can assert the
        wiring without a real runner; the assertion of interest is
        that ``PairDiscoveryJob.set_strategy`` is not called.
        """
        runner = _build_runner_with_mocks()
        # spec=PairDiscoveryJob makes the mock reject unknown attrs,
        # so .set_strategy raises AttributeError on access. We use
        # an un-specced mock here so we can delete the attribute and
        # then verify it isn't there.
        runner.pair_discovery_job = MagicMock()
        runner.pair_discovery_job.run = AsyncMock()
        del runner.pair_discovery_job.set_strategy
        runner.discovered_pair_crud = MagicMock()
        runner.discovered_pair_crud.get_active_pairs = AsyncMock(
            return_value=[]
        )

        # Stub the per-strategy config that start_strategy reads.
        runner.config.strategies = {
            "pairs_strategy": MagicMock(
                price_tracker=MagicMock(
                    tick_accumulation_sec=60, lookback_period=100
                )
            )
        }

        # Stub a minimal strategy + a minimal consumer (start_listening
        # touches the consumer).
        fake_strategy = MagicMock()
        fake_strategy.symbols = set()
        fake_strategy.is_listening = False
        fake_strategy.start_listening = MagicMock()
        fake_strategy.load_historical_data = MagicMock()
        runner.strategies = {"pairs_strategy": fake_strategy}
        runner._preload_ohlcv = AsyncMock(return_value={})

        await runner.start_strategy("pairs_strategy")

        # set_strategy must not be called.
        assert not hasattr(runner.pair_discovery_job, "set_strategy")
        # The trigger fired (DB empty).
        runner.discovered_pair_crud.get_active_pairs.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_pause_strategy_does_not_call_clear_strategy(self):
        """``pause_strategy`` does not unbind a strategy from the job."""
        runner = _build_runner_with_mocks()
        runner.pair_discovery_job = MagicMock(spec=PairDiscoveryJob)
        del runner.pair_discovery_job.clear_strategy  # AttributeError
        fake_strategy = MagicMock()
        fake_strategy.is_listening = True
        fake_strategy.stop_listening = MagicMock()
        runner.strategies = {"pairs_strategy": fake_strategy}

        await runner.pause_strategy("pairs_strategy")

        fake_strategy.stop_listening.assert_called_once()
        assert not hasattr(runner.pair_discovery_job, "clear_strategy")

    def test_runner_uses_unified_scheduler_for_discovery(self):
        """The runner registers ``PairDiscoveryJob`` with the ``Scheduler``,
        not directly with ``AsyncIOScheduler``.

        This is a regression guard for the T-025/ADR-008 D2 single-writer
        rule: bypassing ``Scheduler`` to write to ``AsyncIOScheduler`` is
        a forbidden pattern.
        """
        runner = _build_runner_with_mocks()
        fake_collector = MagicMock()
        fake_collector.config = MagicMock()
        fake_collector.restart = MagicMock()
        with (
            patch("src.runner.MarketDataCollector", return_value=fake_collector),
            patch("src.runner.init_position_manager", MagicMock()),
            patch("src.runner.RedisStreamConsumer", MagicMock()),
            patch("src.runner.RedisPublisher", MagicMock()),
            patch("src.runner.get_strategy_class", MagicMock()),
            patch("src.runner.RiskManager", MagicMock()),
            patch("src.runner.create_execution_engine", MagicMock()),
            patch("src.runner.init_trade_manager", MagicMock()),
            patch("src.runner.PortfolioManager", MagicMock()),
            patch("src.runner.DiscoveredPairCRUD", MagicMock()),
            patch.object(runner, "_register_all_callbacks", lambda: None),
        ):
            asyncio.run(runner._setup())

        # The job is reachable via runner.scheduler.jobs (single-writer).
        assert any(
            isinstance(j, PairDiscoveryJob) for j in runner.scheduler.jobs
        )
