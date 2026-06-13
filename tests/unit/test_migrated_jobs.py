"""Unit tests for the three migrated BaseJob subclasses (T-025b).

Covers:
- PositionReconcilerJob conforms to BaseJob: job_id, interval_sec
  from config; run() is the BaseJob entry point; check() remains as
  a backward-compat alias.
- PairDiscoveryJob conforms to BaseJob: job_id, interval_sec and
  enabled from the late-bound strategy; run() is a no-op when no
  strategy is bound; set_strategy/clear_strategy work.
- MarketCollectorRestartJob conforms to BaseJob: job_id, interval_sec
  injected; run() delegates to MarketDataCollector.restart and
  swallows transient errors.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.market_collector.collector import MarketDataCollector
from src.market_collector.jobs import MarketCollectorRestartJob
from src.pair_discovery.job import PairDiscoveryJob
from src.position_reconciler.config import PositionReconcilerConfig
from src.position_reconciler.job import PositionReconcilerJob
from src.position_reconciler.models import ReconciliationReport
from src.position_manager.base import BasePositionManager
from src.scheduler.base import BaseJob
from src.streams.publisher import BasePublisher


def _fake_position_manager() -> MagicMock:
    pm = MagicMock(spec=BasePositionManager)
    return pm


def _fake_publisher() -> MagicMock:
    p = MagicMock(spec=BasePublisher)
    p.publish = AsyncMock(return_value="x")
    return p


# ===========================================================================
# PositionReconcilerJob
# ===========================================================================


class TestPositionReconcilerJobConforms:
    def test_subclass_of_basejob(self):
        """``PositionReconcilerJob`` is a BaseJob subclass (ADR-008 D1)."""
        assert issubclass(PositionReconcilerJob, BaseJob)

    def test_job_id_is_position_reconciler(self):
        """The job_id property returns the Scheduler id."""
        pm = _fake_position_manager()
        ec = MagicMock()
        cfg = PositionReconcilerConfig()
        job = PositionReconcilerJob(
            position_manager=pm, exchange_client=ec, config=cfg, publisher=_fake_publisher()
        )
        assert job.job_id == "position_reconciler"

    def test_interval_sec_reads_from_config(self):
        """``interval_sec`` is a @property that reads from the config."""
        pm = _fake_position_manager()
        ec = MagicMock()
        cfg = PositionReconcilerConfig(interval_sec=120)
        job = PositionReconcilerJob(
            position_manager=pm, exchange_client=ec, config=cfg, publisher=_fake_publisher()
        )
        assert job.interval_sec == 120

    def test_enabled_reads_from_config(self):
        """``enabled`` is a @property that reads from the config."""
        pm = _fake_position_manager()
        ec = MagicMock()
        cfg = PositionReconcilerConfig(enabled=False)
        job = PositionReconcilerJob(
            position_manager=pm, exchange_client=ec, config=cfg, publisher=_fake_publisher()
        )
        assert job.enabled is False
        cfg2 = PositionReconcilerConfig(enabled=True)
        job2 = PositionReconcilerJob(
            position_manager=pm, exchange_client=ec, config=cfg2, publisher=_fake_publisher()
        )
        assert job2.enabled is True


class TestPositionReconcilerJobRun:
    def test_run_is_coroutine(self):
        """``run`` is the BaseJob entry point — it's a coroutine function."""
        import inspect

        assert inspect.iscoroutinefunction(PositionReconcilerJob.run)

    def test_check_is_backward_compat_alias_for_run(self):
        """``check()`` still exists and is also a coroutine; calls ``run``."""
        import inspect

        assert inspect.iscoroutinefunction(PositionReconcilerJob.check)

    @pytest.mark.asyncio
    async def test_check_delegates_to_run(self):
        """``check()`` returns the same value as ``run()``."""
        pm = _fake_position_manager()
        ec = MagicMock()
        ec.account_info = AsyncMock(return_value=MagicMock(positions=[]))
        pm.get_all_active_positions = AsyncMock(return_value=[])
        cfg = PositionReconcilerConfig()
        job = PositionReconcilerJob(
            position_manager=pm, exchange_client=ec, config=cfg, publisher=_fake_publisher()
        )
        # Stub the engine by patching the reconcile engine return.
        with pytest.MonkeyPatch.context() as mp:
            fake_report = MagicMock(spec=ReconciliationReport)
            fake_report.discrepancies = []
            mp.setattr(
                "src.position_reconciler.job.reconcile",
                lambda *a, **kw: fake_report,
            )
            r1 = await job.run()
            r2 = await job.check()
            assert r1 is fake_report
            assert r2 is fake_report


# ===========================================================================
# PairDiscoveryJob
# ===========================================================================


def _fake_strategy() -> MagicMock:
    """A strategy stub with the minimum config PairDiscoveryJob needs."""
    s = MagicMock()
    pair_source = MagicMock()
    pair_source.auto_select = True
    pair_source.lookback_days = 30
    pair_source.universe = "top20"
    pair_source.check_interval_sec = 600
    s.config.pair_source = pair_source
    return s


class TestPairDiscoveryJobConforms:
    def test_subclass_of_basejob(self):
        """``PairDiscoveryJob`` is a BaseJob subclass (ADR-008 D1)."""
        assert issubclass(PairDiscoveryJob, BaseJob)

    def test_job_id_is_pair_discovery(self):
        """The job_id property returns the Scheduler id."""
        job = PairDiscoveryJob()
        assert job.job_id == "pair_discovery"


class TestPairDiscoveryJobLateBinding:
    def test_default_construction_has_no_strategy(self):
        """A new job with no strategy has ``_strategy is None``."""
        job = PairDiscoveryJob()
        assert job._strategy is None
        assert not hasattr(job, "pair_source") or job.pair_source is None

    def test_set_strategy_binds_and_refreshes_config(self):
        """``set_strategy`` rebinds and refreshes pair_source + lookback_days."""
        job = PairDiscoveryJob()
        s = _fake_strategy()
        job.set_strategy(s)
        assert job._strategy is s
        assert job.pair_source is s.config.pair_source
        assert job.lookback_days == 30

    def test_clear_strategy_unbinds(self):
        """``clear_strategy`` resets the strategy + pair_source."""
        job = PairDiscoveryJob()
        job.set_strategy(_fake_strategy())
        job.clear_strategy()
        assert job._strategy is None
        assert job.pair_source is None  # type: ignore[unreachable]

    def test_enabled_is_always_true(self):
        """``enabled`` is always True so the scheduler registers the job.

        The job is registered at runner-startup time, when no strategy
        is bound yet. Registration cannot be deferred to
        ``set_strategy`` time (the scheduler's ``start()`` is one-shot
        per ADR-008 § Decision 2). The actual gating lives in
        ``run()`` (no-op when no strategy) and ``_should_run()`` (skip
        when the bound strategy is not auto-select).
        """
        assert PairDiscoveryJob().enabled is True

    def test_should_run_false_when_no_strategy(self):
        """``_should_run`` returns False when no strategy is bound."""
        job = PairDiscoveryJob()
        assert job._should_run() is False

    def test_should_run_false_when_auto_select_false(self):
        """``_should_run`` returns False when the bound strategy's
        ``pair_source.auto_select`` is False (the per-strategy opt-in
        is the only place the per-strategy notion survives under the
        singleton design — ADR-008 D3)."""
        s = _fake_strategy()
        s.config.pair_source.auto_select = False
        job = PairDiscoveryJob()
        job.set_strategy(s)
        assert job._should_run() is False

    def test_should_run_true_when_auto_select_true_and_no_pairs(self):
        """``_should_run`` returns True when the strategy is auto-select
        and has no pairs in memory."""
        job = PairDiscoveryJob(strategy=_fake_strategy())
        # _pairs is a MagicMock by default, which is truthy, so we
        # explicitly clear it.
        job._strategy._pairs = {}
        assert job._should_run() is True

    def test_interval_sec_reads_from_bound_strategy(self):
        """``interval_sec`` reads from the bound strategy's pair_source."""
        s = _fake_strategy()
        s.config.pair_source.check_interval_sec = 123
        job = PairDiscoveryJob(strategy=s)
        assert job.interval_sec == 123

    def test_interval_sec_falls_back_when_no_strategy(self):
        """Without a strategy, ``interval_sec`` falls back to 900 s."""
        job = PairDiscoveryJob()
        assert job.interval_sec == 900.0


class TestPairDiscoveryJobRun:
    def test_run_is_coroutine(self):
        import inspect

        assert inspect.iscoroutinefunction(PairDiscoveryJob.run)

    @pytest.mark.asyncio
    async def test_run_is_noop_when_no_strategy(self):
        """``run()`` is a no-op when no strategy is bound (ADR-008 D3)."""
        job = PairDiscoveryJob()
        # No exception, no I/O — just returns.
        await job.run()

    @pytest.mark.asyncio
    async def test_run_is_noop_when_auto_select_false(self):
        """``run()`` is a no-op when the bound strategy is not auto-select."""
        s = _fake_strategy()
        s.config.pair_source.auto_select = False
        job = PairDiscoveryJob(strategy=s)
        await job.run()


# ===========================================================================
# MarketCollectorRestartJob
# ===========================================================================


class TestMarketCollectorRestartJobConforms:
    def test_subclass_of_basejob(self):
        """``MarketCollectorRestartJob`` is a BaseJob subclass."""
        assert issubclass(MarketCollectorRestartJob, BaseJob)

    def test_job_id_is_market_collector_restart(self):
        """The job_id property returns the Scheduler id."""
        collector = MagicMock(spec=MarketDataCollector)
        job = MarketCollectorRestartJob(collector=collector, interval_sec=60)
        assert job.job_id == "market_collector_restart"

    def test_interval_sec_is_injected(self):
        """``interval_sec`` is the value passed at construction."""
        collector = MagicMock(spec=MarketDataCollector)
        job = MarketCollectorRestartJob(collector=collector, interval_sec=42)
        assert job.interval_sec == 42


class TestMarketCollectorRestartJobRun:
    def test_run_is_coroutine(self):
        import inspect

        assert inspect.iscoroutinefunction(MarketCollectorRestartJob.run)

    @pytest.mark.asyncio
    async def test_run_calls_collector_restart(self):
        """``run()`` delegates to ``MarketDataCollector.restart``."""
        collector = MagicMock(spec=MarketDataCollector)
        collector.restart = AsyncMock()
        job = MarketCollectorRestartJob(collector=collector, interval_sec=60)
        await job.run()
        collector.restart.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_swallows_transient_errors(self):
        """``run()`` logs and continues when ``restart`` raises."""
        collector = MagicMock(spec=MarketDataCollector)
        collector.restart = AsyncMock(side_effect=RuntimeError("redis blip"))
        job = MarketCollectorRestartJob(collector=collector, interval_sec=60)
        # Must not raise — the next tick retries.
        await job.run()
        collector.restart.assert_awaited_once()
