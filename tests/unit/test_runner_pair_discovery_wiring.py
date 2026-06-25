"""Regression tests for PairDiscoveryJob wiring in Runner (T-027).

The pair-discovery job is decoupled from the strategy (ADR-009) and
starts disabled. The runner toggles its scheduling:

  - ``start_strategy("pairs_strategy")`` / ``start_all_strategies()``:
    enable the job, resume it with the Scheduler, and fire an immediate
    run (the job's own ``_should_run()`` DB gate skips the run if active
    pairs already exist).

  - ``pause_strategy("pairs_strategy")`` / ``pause_all_strategies()``:
    disable the job and pause it with the Scheduler.

This file also keeps the T-026 / ADR-009 binding guard: the runner
never calls ``set_strategy`` / ``clear_strategy`` on the job.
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

    runner.pair_discovery_job = None
    runner.basket_discovery_jobs = {}

    return runner


def _setup_runner(runner):
    """Run ``_setup`` with the standard patches."""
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


def test_pair_discovery_job_added_disabled_in_setup():
    """``Runner._setup`` adds the job to the Scheduler, but disabled."""
    runner = _build_runner_with_mocks()
    _setup_runner(runner)

    discovery_jobs = [
        j for j in runner.scheduler.jobs if isinstance(j, PairDiscoveryJob)
    ]
    assert len(discovery_jobs) == 1
    assert runner.pair_discovery_job is discovery_jobs[0]
    assert discovery_jobs[0].enabled is False
    assert discovery_jobs[0].crud is runner.discovered_pair_crud


def test_pair_discovery_job_not_registered_with_apscheduler_on_start():
    """A disabled job is not registered with APScheduler at startup."""
    runner = _build_runner_with_mocks()
    _setup_runner(runner)

    with (
        patch.object(runner, "_setup", AsyncMock()),
        patch.object(runner, "_bootstrap", AsyncMock()),
    ):
        asyncio.run(runner._schedule())

    add_job_calls = runner.scheduler._aps.add_job.call_args_list
    registered_ids = [c.kwargs.get("id") for c in add_job_calls]
    assert "pair_discovery" not in registered_ids


@pytest.mark.asyncio
async def test_start_strategy_enables_and_runs_discovery_immediately():
    """``start_strategy("pairs_strategy")`` enables, resumes, and runs now."""
    runner = _build_runner_with_mocks()
    runner.pair_discovery_job = MagicMock(spec=PairDiscoveryJob)
    runner.pair_discovery_job.enabled = False

    fake_strategy = MagicMock()
    fake_strategy.symbols = set()
    fake_strategy.is_listening = False
    fake_strategy.start_listening = MagicMock()
    fake_strategy.load_historical_data = MagicMock()
    runner.strategies = {"pairs_strategy": fake_strategy}
    runner._preload_ohlcv = AsyncMock(return_value={})
    runner.config.strategies = {
        "pairs_strategy": MagicMock(
            price_tracker=MagicMock(
                tick_accumulation_sec=60, lookback_period=100
            )
        )
    }

    with (
        patch.object(runner.scheduler, "resume_job") as mock_resume,
        patch.object(runner.scheduler, "run_job_now") as mock_run_now,
    ):
        await runner.start_strategy("pairs_strategy")

    assert runner.pair_discovery_job.enabled is True
    fake_strategy.start_listening.assert_called_once()
    mock_resume.assert_called_once_with("pair_discovery")
    mock_run_now.assert_called_once_with("pair_discovery")


@pytest.mark.asyncio
async def test_start_strategy_does_not_touch_discovery_for_other_strategies():
    """Starting a non-pair strategy does not enable pair discovery."""
    runner = _build_runner_with_mocks()
    runner.pair_discovery_job = MagicMock(spec=PairDiscoveryJob)
    runner.pair_discovery_job.enabled = False

    fake_strategy = MagicMock()
    fake_strategy.symbols = set()
    fake_strategy.is_listening = False
    fake_strategy.start_listening = MagicMock()
    fake_strategy.load_historical_data = MagicMock()
    runner.strategies = {"trend_strategy": fake_strategy}
    runner._preload_ohlcv = AsyncMock(return_value={})
    runner.config.strategies = {
        "trend_strategy": MagicMock(
            price_tracker=MagicMock(
                tick_accumulation_sec=60, lookback_period=100
            )
        )
    }

    with (
        patch.object(runner.scheduler, "resume_job") as mock_resume,
        patch.object(runner.scheduler, "run_job_now") as mock_run_now,
    ):
        await runner.start_strategy("trend_strategy")

    assert runner.pair_discovery_job.enabled is False
    mock_resume.assert_not_called()
    mock_run_now.assert_not_called()


@pytest.mark.asyncio
async def test_pause_strategy_pauses_discovery_job():
    """``pause_strategy("pairs_strategy")`` disables and pauses the job."""
    runner = _build_runner_with_mocks()
    runner.pair_discovery_job = MagicMock(spec=PairDiscoveryJob)
    runner.pair_discovery_job.enabled = True

    fake_strategy = MagicMock()
    fake_strategy.is_listening = True
    fake_strategy.stop_listening = MagicMock()
    runner.strategies = {"pairs_strategy": fake_strategy}

    with patch.object(runner.scheduler, "pause_job") as mock_pause:
        await runner.pause_strategy("pairs_strategy")

    fake_strategy.stop_listening.assert_called_once()
    assert runner.pair_discovery_job.enabled is False
    mock_pause.assert_called_once_with("pair_discovery")


@pytest.mark.asyncio
async def test_pause_all_strategies_pauses_discovery_job():
    """``pause_all_strategies`` disables and pauses both pair and
    basket discovery jobs (ADR-017 D3: basket jobs are a dict keyed by
    strategy name, one per basket instance)."""
    runner = _build_runner_with_mocks()
    runner.pair_discovery_job = MagicMock(spec=PairDiscoveryJob)
    runner.pair_discovery_job.enabled = True
    basket_job = MagicMock()
    basket_job.enabled = True
    runner.basket_discovery_jobs = {"basket_strategy_3": basket_job}

    fake_strategy = MagicMock()
    fake_strategy.is_listening = True
    fake_strategy.stop_listening = MagicMock()
    runner.strategies = {"pairs_strategy": fake_strategy}

    with patch.object(runner.scheduler, "pause_job") as mock_pause:
        await runner.pause_all_strategies()

    fake_strategy.stop_listening.assert_called_once()
    assert runner.pair_discovery_job.enabled is False
    assert basket_job.enabled is False
    mock_pause.assert_any_call("pair_discovery")
    mock_pause.assert_any_call("basket_discovery:basket_strategy_3")


@pytest.mark.asyncio
async def test_start_all_strategies_enables_discovery_for_pairs():
    """``start_all_strategies`` enables/resumes pair discovery."""
    runner = _build_runner_with_mocks()
    runner.pair_discovery_job = MagicMock(spec=PairDiscoveryJob)
    runner.pair_discovery_job.enabled = False

    fake_strategy = MagicMock()
    fake_strategy.symbols = set()
    fake_strategy.is_listening = False
    fake_strategy.start_listening = MagicMock()
    fake_strategy.load_historical_data = MagicMock()
    runner.strategies = {"pairs_strategy": fake_strategy}
    runner._preload_ohlcv = AsyncMock(return_value={})
    runner.config.strategies = {
        "pairs_strategy": MagicMock(
            price_tracker=MagicMock(
                tick_accumulation_sec=60, lookback_period=100
            )
        )
    }

    with (
        patch.object(runner.scheduler, "resume_job") as mock_resume,
        patch.object(runner.scheduler, "run_job_now") as mock_run_now,
    ):
        await runner.start_all_strategies()

    assert runner.pair_discovery_job.enabled is True
    mock_resume.assert_called_once_with("pair_discovery")
    mock_run_now.assert_called_once_with("pair_discovery")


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

    The runner is allowed to touch ``pair_discovery_job`` for:
    (1) construct it in ``_setup``; (2) toggle ``enabled`` and call
    Scheduler pause/resume/run_job_now from the strategy lifecycle
    hooks (T-027). Every other access is a binding violation.
    """

    def test_setup_does_not_call_set_strategy(self):
        """``_setup`` builds the job and registers it; no strategy binding."""
        runner = _build_runner_with_mocks()
        _setup_runner(runner)
        assert not hasattr(runner.pair_discovery_job, "set_strategy")

    @pytest.mark.asyncio
    async def test_start_strategy_does_not_call_set_strategy(self):
        """``start_strategy`` does not bind a strategy to the job."""
        runner = _build_runner_with_mocks()
        runner.pair_discovery_job = MagicMock(spec=PairDiscoveryJob)
        runner.pair_discovery_job.enabled = False

        fake_strategy = MagicMock()
        fake_strategy.symbols = set()
        fake_strategy.is_listening = False
        fake_strategy.start_listening = MagicMock()
        fake_strategy.load_historical_data = MagicMock()
        runner.strategies = {"pairs_strategy": fake_strategy}
        runner._preload_ohlcv = AsyncMock(return_value={})
        runner.config.strategies = {
            "pairs_strategy": MagicMock(
                price_tracker=MagicMock(
                tick_accumulation_sec=60, lookback_period=100
            )
            )
        }

        with (
            patch.object(runner.scheduler, "resume_job") as mock_resume,
            patch.object(runner.scheduler, "run_job_now") as mock_run_now,
        ):
            await runner.start_strategy("pairs_strategy")

        assert not hasattr(runner.pair_discovery_job, "set_strategy")
        mock_resume.assert_called_once_with("pair_discovery")
        mock_run_now.assert_called_once_with("pair_discovery")

    @pytest.mark.asyncio
    async def test_pause_strategy_does_not_call_clear_strategy(self):
        """``pause_strategy`` does not unbind a strategy from the job."""
        runner = _build_runner_with_mocks()
        runner.pair_discovery_job = MagicMock(spec=PairDiscoveryJob)
        runner.pair_discovery_job.enabled = True
        # accessing .clear_strategy will raise AttributeError
        del runner.pair_discovery_job.clear_strategy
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
        _setup_runner(runner)

        assert any(
            isinstance(j, PairDiscoveryJob) for j in runner.scheduler.jobs
        )
