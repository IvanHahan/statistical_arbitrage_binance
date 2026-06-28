"""Unit tests for the three migrated BaseJob subclasses (T-025b; T-026).

Covers:
- PositionReconcilerJob conforms to BaseJob: job_id, interval_sec
  from config; run() is the BaseJob entry point; check() remains as
  a backward-compat alias.
- PairDiscoveryJob conforms to BaseJob: job_id, interval_sec from
  ``DiscoveryConfig.check_interval_sec``; run() is gated by an async
  DB query against ``DiscoveredPairCRUD.get_active_pairs``. The job
  is **decoupled from the strategy** (T-026; ADR-009): no
  ``set_strategy`` / ``clear_strategy`` mutators, no ``strategy``
  constructor arg, no ``_strategy._pairs`` reach-in.
- MarketCollectorRestartJob conforms to BaseJob: job_id, interval_sec
  injected; run() delegates to MarketDataCollector.restart and
  swallows transient errors.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.market_collector.collector import MarketDataCollector
from src.market_collector.jobs import (
    MarketCollectorRestartJob,
    TickerHeartbeatJob,
)
from src.pair_discovery.job import PairDiscoveryJob
from src.pair_discovery.models import DiscoveryConfig
from src.position_manager.base import BasePositionManager
from src.position_reconciler.config import PositionReconcilerConfig
from src.position_reconciler.job import PositionReconcilerJob
from src.position_reconciler.models import ReconciliationReport
from src.scheduler.base import BaseJob
from src.streams.publisher import BasePublisher


def _fake_position_manager() -> MagicMock:
    pm = MagicMock(spec=BasePositionManager)
    return pm


def _fake_publisher() -> MagicMock:
    p = MagicMock(spec=BasePublisher)
    p.publish = AsyncMock(return_value="x")
    return p


def _fake_crud(active_pairs=None, side_effect=None) -> MagicMock:
    """A ``DiscoveredPairCRUD`` stub with the one method the job calls."""
    crud = MagicMock()
    if side_effect is not None:
        crud.get_active_pairs = AsyncMock(side_effect=side_effect)
    else:
        crud.get_active_pairs = AsyncMock(return_value=active_pairs or [])
    crud.save_pairs = AsyncMock()
    return crud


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
            position_manager=pm,
            exchange_client=ec,
            config=cfg,
            publisher=_fake_publisher(),
        )
        assert job.job_id == "position_reconciler"

    def test_interval_sec_reads_from_config(self):
        """``interval_sec`` is a @property that reads from the config."""
        pm = _fake_position_manager()
        ec = MagicMock()
        cfg = PositionReconcilerConfig(interval_sec=120)
        job = PositionReconcilerJob(
            position_manager=pm,
            exchange_client=ec,
            config=cfg,
            publisher=_fake_publisher(),
        )
        assert job.interval_sec == 120

    def test_enabled_reads_from_config(self):
        """``enabled`` is a @property that reads from the config."""
        pm = _fake_position_manager()
        ec = MagicMock()
        cfg = PositionReconcilerConfig(enabled=False)
        job = PositionReconcilerJob(
            position_manager=pm,
            exchange_client=ec,
            config=cfg,
            publisher=_fake_publisher(),
        )
        assert job.enabled is False
        cfg2 = PositionReconcilerConfig(enabled=True)
        job2 = PositionReconcilerJob(
            position_manager=pm,
            exchange_client=ec,
            config=cfg2,
            publisher=_fake_publisher(),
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
            position_manager=pm,
            exchange_client=ec,
            config=cfg,
            publisher=_fake_publisher(),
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
# PairDiscoveryJob — T-026 / ADR-009: decoupled from strategy, DB-gated
# ===========================================================================


class TestPairDiscoveryJobConforms:
    def test_subclass_of_basejob(self):
        """``PairDiscoveryJob`` is a BaseJob subclass (ADR-008 D1)."""
        assert issubclass(PairDiscoveryJob, BaseJob)

    def test_job_id_is_pair_discovery(self):
        """The job_id property returns the Scheduler id."""
        job = PairDiscoveryJob()
        assert job.job_id == "pair_discovery"


class TestPairDiscoveryJobDecoupled:
    """T-026 / ADR-009: the job no longer references a strategy.

    These tests are the binding guard: ``set_strategy``,
    ``clear_strategy``, the ``strategy`` property, and the ``strategy=``
    constructor arg are all gone. Re-introducing any of them requires
    a new ADR that supersedes ADR-009 D1/D3.
    """

    def test_no_set_strategy_attr(self):
        """The ``set_strategy`` mutator is gone (ADR-009 D3)."""
        assert not hasattr(PairDiscoveryJob, "set_strategy")

    def test_no_clear_strategy_attr(self):
        """The ``clear_strategy`` mutator is gone (ADR-009 D3)."""
        assert not hasattr(PairDiscoveryJob, "clear_strategy")

    def test_no_strategy_property(self):
        """The ``strategy`` property is gone (ADR-009 D3)."""
        assert not hasattr(PairDiscoveryJob, "strategy")

    def test_no_strategy_field_on_instance(self):
        """Instances have no ``_strategy`` attribute."""
        job = PairDiscoveryJob()
        assert not hasattr(job, "_strategy")
        assert not hasattr(job, "pair_source")

    def test_init_rejects_strategy_kwarg(self):
        """Passing ``strategy=`` raises ``TypeError`` (ADR-009 D3).

        Static guard: re-introducing the arg is a breaking change that
        must fail loudly at instantiation time.
        """
        with pytest.raises(TypeError):
            PairDiscoveryJob(strategy=MagicMock())  # type: ignore[call-arg]

    def test_no_base_strategy_import_in_module(self):
        """``src/pair_discovery/job.py`` does not import ``BaseStrategy``."""
        import ast

        import src.pair_discovery.job as job_module

        # Parse the source and check imports (not docstring content).
        source = open(job_module.__file__).read()
        tree = ast.parse(source)
        imported_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    imported_names.add(alias.asname or alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imported_names.add(alias.asname or alias.name.split(".")[0])
        assert "BaseStrategy" not in imported_names
        assert "base_strategy" not in {
            node.module for node in tree.body if isinstance(node, ast.ImportFrom)
        }

    def test_enabled_is_false_by_default(self):
        """``enabled`` is False until the runner starts the pair strategy.

        The runner toggles the flag via ``pair_discovery_job.enabled``
        and uses Scheduler pause/resume to control scheduling (T-027).
        The DB gate in ``_should_run`` still decides per-tick whether
        to do actual discovery work.
        """
        assert PairDiscoveryJob().enabled is False

    def test_enabled_can_be_toggled(self):
        """The runner can enable/disable the job by setting the attribute."""
        job = PairDiscoveryJob()
        assert job.enabled is False
        job.enabled = True
        assert job.enabled is True
        job.enabled = False
        assert job.enabled is False

    def test_interval_sec_reads_from_discovery_config(self):
        """``interval_sec`` reads from ``DiscoveryConfig.check_interval_sec``."""
        cfg = DiscoveryConfig(check_interval_sec=123)
        job = PairDiscoveryJob(discovery_config=cfg)
        assert job.interval_sec == 123.0

    def test_interval_sec_default_is_900(self):
        """``interval_sec`` default is 900 s (15 min)."""
        job = PairDiscoveryJob()
        assert job.interval_sec == 900.0


class TestPairDiscoveryJobShouldRun:
    """T-026 / ADR-009 D1: ``_should_run`` queries the DB, not the strategy."""

    @pytest.mark.asyncio
    async def test_returns_true_when_db_empty(self):
        """Empty DB → run discovery (no active pairs to skip)."""
        crud = _fake_crud(active_pairs=[])
        job = PairDiscoveryJob(crud=crud)
        assert await job._should_run() is True
        crud.get_active_pairs.assert_awaited_once_with(strategy_type="pairs_strategy")

    @pytest.mark.asyncio
    async def test_returns_false_when_db_has_active_pairs(self):
        """Populated DB → skip (active pairs exist; re-discovery is wasteful)."""
        crud = _fake_crud(active_pairs=[MagicMock()])
        job = PairDiscoveryJob(crud=crud)
        assert await job._should_run() is False

    @pytest.mark.asyncio
    async def test_returns_false_on_crud_error(self):
        """Transient CRUD errors are swallowed (return False, log warning)."""
        crud = _fake_crud(side_effect=RuntimeError("db down"))
        job = PairDiscoveryJob(crud=crud)
        assert await job._should_run() is False

    @pytest.mark.asyncio
    async def test_returns_false_when_crud_and_db_pool_unset(self):
        """No CRUD and no db_pool → cannot gate (return False)."""
        job = PairDiscoveryJob()
        assert await job._should_run() is False

    @pytest.mark.asyncio
    async def test_lazy_builds_crud_from_db_pool(self):
        """If CRUD is None but db_pool is provided, the gate builds CRUD lazily."""
        db_pool = MagicMock()
        job = PairDiscoveryJob(db_pool=db_pool)
        # We can't easily construct a real DiscoveredPairCRUD in a unit
        # test without an asyncpg pool, so we patch the class to a stub.
        with pytest.MonkeyPatch.context() as mp:
            from src.pair_discovery import job as job_module

            stub_crud = _fake_crud(active_pairs=[])
            mp.setattr(job_module, "DiscoveredPairCRUD", lambda pool: stub_crud)
            assert await job._should_run() is True
            assert job.crud is stub_crud

    def test_should_run_is_coroutine(self):
        """``_should_run`` is async (the DB gate is I/O)."""
        import inspect

        assert inspect.iscoroutinefunction(PairDiscoveryJob._should_run)


class TestPairDiscoveryJobRun:
    def test_run_is_coroutine(self):
        import inspect

        assert inspect.iscoroutinefunction(PairDiscoveryJob.run)

    @pytest.mark.asyncio
    async def test_run_is_noop_when_db_has_active_pairs(self):
        """``run()`` is a no-op when ``_should_run()`` returns False."""
        crud = _fake_crud(active_pairs=[MagicMock()])
        job = PairDiscoveryJob(
            crud=crud,
            publisher=_fake_publisher(),
            exchange_client=MagicMock(),
            db_pool=MagicMock(),
            process_pool=MagicMock(),
        )
        # No exception, no I/O — just returns.
        await job.run()
        # Publisher is never touched.
        job.publisher.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_is_noop_when_lock_held(self):
        """``run()`` is a no-op when another run is already in progress.

        We pre-acquire the lock to simulate a concurrent run.
        """
        job = PairDiscoveryJob(
            crud=_fake_crud(active_pairs=[]),
            publisher=_fake_publisher(),
            exchange_client=MagicMock(),
            db_pool=MagicMock(),
            process_pool=MagicMock(),
        )
        # Pre-acquire the lock so the next ``run()`` short-circuits.
        await job._lock.acquire()
        try:
            await job.run()
        finally:
            job._lock.release()
        job.publisher.publish.assert_not_called()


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


# ===========================================================================
# TickerHeartbeatJob (T-029)
# ===========================================================================


class TestTickerHeartbeatJobConforms:
    def test_subclass_of_basejob(self):
        """``TickerHeartbeatJob`` is a BaseJob subclass."""
        assert issubclass(TickerHeartbeatJob, BaseJob)

    def test_job_id_is_ticker_heartbeat(self):
        """The job_id property returns the Scheduler id."""
        collector = MagicMock(spec=MarketDataCollector)
        publisher = MagicMock(spec=BasePublisher)
        job = TickerHeartbeatJob(
            collector=collector,
            publisher=publisher,
            stream_prefix="market_data",
            interval_sec=1.0,
        )
        assert job.job_id == "ticker_heartbeat"

    def test_interval_sec_is_injected(self):
        """``interval_sec`` is the value passed at construction."""
        collector = MagicMock(spec=MarketDataCollector)
        publisher = MagicMock(spec=BasePublisher)
        job = TickerHeartbeatJob(
            collector=collector,
            publisher=publisher,
            stream_prefix="market_data",
            interval_sec=2.5,
        )
        assert job.interval_sec == 2.5


class TestTickerHeartbeatJobRun:
    def test_run_is_coroutine(self):
        import inspect

        assert inspect.iscoroutinefunction(TickerHeartbeatJob.run)

    @pytest.mark.asyncio
    async def test_run_publishes_per_symbol_and_unified(self):
        """``run()`` reads the collector cache and publishes per-symbol + unified."""
        from src.domain import TickData

        collector = MagicMock(spec=MarketDataCollector)
        publisher = MagicMock(spec=BasePublisher)
        publisher.publish = AsyncMock()

        collector.get_all_last_known_ticks = MagicMock(
            return_value={
                "BTCUSDT": TickData(
                    symbol="BTCUSDT",
                    price=65000.0,
                    volume=1.0,
                    bid=65000.0,
                    ask=65000.0,
                    bid_volume=1.0,
                    ask_volume=1.0,
                )
            }
        )
        job = TickerHeartbeatJob(
            collector=collector,
            publisher=publisher,
            stream_prefix="market_data",
            interval_sec=1.0,
        )
        await job.run()

        # Per-symbol and unified stream both published
        assert publisher.publish.await_count == 2
        keys = [c.args[0] for c in publisher.publish.await_args_list]
        assert "market_data:BTCUSDT" in keys
        assert "market_data:all" in keys

    @pytest.mark.asyncio
    async def test_run_swallows_cache_read_errors(self):
        """``run()`` logs and continues when the cache read raises."""
        collector = MagicMock(spec=MarketDataCollector)
        collector.get_all_last_known_ticks = MagicMock(
            side_effect=RuntimeError("cache unavailable")
        )
        publisher = MagicMock(spec=BasePublisher)
        publisher.publish = AsyncMock()
        job = TickerHeartbeatJob(
            collector=collector,
            publisher=publisher,
            stream_prefix="market_data",
            interval_sec=1.0,
        )
        # Must not raise — the next tick retries.
        await job.run()
        publisher.publish.assert_not_awaited()
