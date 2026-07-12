"""Multi-instance ``BasketStrategy`` wiring in ``Runner`` (ADR-017 D3).

Binding tests for the runner side of ADR-017:

- ``_setup`` builds **one** ``BasketDiscoveryJob`` per ``BasketStrategy``
  instance (one per basket size), each scoped to its ``strategy_name`` with
  a unique ``job_id`` (``basket_discovery:{name}``) and its own
  ``BasketDiscoveryConfig`` (per-name ``basket_size`` + ``universe``).
- ``start_strategy(<basket_name>)`` enables/resumes/fires **only** that
  instance's job; ``pause_strategy`` / ``pause_all_strategies`` pause the
  right subset.
- ``_basket_discovery_config`` resolves the per-name discovery config and
  falls back to a default (with a warning) when an entry is missing.

Supersedes ADR-016 § D6's singleton statement.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.basket_discovery.job import BasketDiscoveryJob
from src.runner import Runner
from src.services.scheduler_service import SchedulerService as Scheduler
from src.services.basket_strategy_service import BasketStrategyService
from src.utils.config import Settings

FOUR_INSTANCE_YAML = """
strategies:
  basket_strategy_3:
    zscore_entry: 2.0
    basket_capital_usd: 1000.0
  basket_strategy_5:
    zscore_entry: 2.0
    basket_capital_usd: 1000.0
  basket_strategy_7:
    zscore_entry: 2.0
    basket_capital_usd: 1000.0
  basket_strategy_10:
    zscore_entry: 2.0
    basket_capital_usd: 1000.0
basket_discoveries:
  basket_strategy_3:  {basket_size: 3,  universe: top100}
  basket_strategy_5:  {basket_size: 5,  universe: top40}
  basket_strategy_7:  {basket_size: 7,  universe: top25}
  basket_strategy_10: {basket_size: 10, universe: top20}
"""


def _settings() -> Settings:
    import tempfile
    from pathlib import Path

    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        f.write(FOUR_INSTANCE_YAML)
        path = Path(f.name)
    return Settings.from_yaml(path)


def _build_runner() -> Runner:
    with patch.object(Runner, "__init__", lambda self, config: None):
        runner = Runner(MagicMock())
    runner.config = _settings()
    runner._reset_components()
    runner.scheduler = Scheduler()
    runner.db = MagicMock()
    runner.redis = MagicMock()
    runner.exchange_client = MagicMock()
    runner.exchange_ws_client = MagicMock()
    runner.process_pool = MagicMock()
    bus_service = MagicMock()
    bus_service.start = AsyncMock()
    bus_service.stop = AsyncMock()
    bus_service._release_dependent = AsyncMock()
    runner.event_bus_service = bus_service
    return runner


async def _setup_jobs(runner) -> None:
    runner.market_collector_service = MagicMock()
    with (
        patch("src.runner.init_position_manager", MagicMock()),
        patch("src.runner.RedisStreamConsumer", MagicMock()),
        patch("src.runner.RedisPublisher", MagicMock()),
        patch("src.runner.RiskManager", MagicMock()),
        patch("src.runner.create_execution_engine", MagicMock()),
        patch("src.runner.TradingService", MagicMock()),
        patch("src.runner.PortfolioManager", MagicMock()),
        patch.object(runner, "_register_all_callbacks", lambda: None),
        patch.object(runner, "_register_market_tick_listeners", lambda: None),
        # NOTE: get_strategy_class is NOT patched → real BasketStrategy
        # instances are built for each basket_strategy_* name.
    ):
        await runner._setup()


# ---------------------------------------------------------------------------
# _setup: one job per basket instance, unique job_id, per-name config
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_setup_builds_one_job_per_basket_instance():
    runner = _build_runner()
    await _setup_jobs(runner)

    assert len(runner.basket_discovery_jobs) == 4
    for size in (3, 5, 7, 10):
        name = f"basket_strategy_{size}"
        assert name in runner.basket_discovery_jobs
        assert isinstance(runner.basket_discovery_jobs[name], BasketDiscoveryJob)


@pytest.mark.asyncio
async def test_setup_assigns_unique_job_ids_per_instance():
    runner = _build_runner()
    await _setup_jobs(runner)

    ids = {name: job.job_id for name, job in runner.basket_discovery_jobs.items()}
    assert ids == {
        "basket_strategy_3": "basket_discovery:basket_strategy_3",
        "basket_strategy_5": "basket_discovery:basket_strategy_5",
        "basket_strategy_7": "basket_discovery:basket_strategy_7",
        "basket_strategy_10": "basket_discovery:basket_strategy_10",
    }
    # Scheduler.add_job is idempotent by job_id; distinct ids mean no collapse.
    assert len(set(ids.values())) == 4


@pytest.mark.asyncio
async def test_setup_threads_per_name_basket_size_and_strategy_name():
    runner = _build_runner()
    await _setup_jobs(runner)

    for size in (3, 5, 7, 10):
        name = f"basket_strategy_{size}"
        job = runner.basket_discovery_jobs[name]
        assert job.strategy_name == name  # scoped to its instance
        assert job.discovery_config.basket_size == size  # per-name config


@pytest.mark.asyncio
async def test_setup_sets_strategy_name_on_each_instance():
    """ADR-017 D2: the runner sets ``strategy.strategy_name = name`` for
    every strategy (the dict key is the SSOT)."""
    runner = _build_runner()
    await _setup_jobs(runner)

    for size in (3, 5, 7, 10):
        name = f"basket_strategy_{size}"
        strat = runner.strategies[name]
        assert isinstance(strat, BasketStrategyService)
        assert strat.strategy_name == name


@pytest.mark.asyncio
async def test_setup_registers_each_job_with_scheduler():
    """Each basket job is handed to ``Scheduler.add_job`` (ADR-008 D5)."""
    runner = _build_runner()
    await _setup_jobs(runner)

    added = [
        j
        for j in runner.scheduler.jobs
        if isinstance(j, BasketDiscoveryJob)
    ]
    assert len(added) == 4
    expected_ids = {f"basket_discovery:{name}" for name in runner.basket_discovery_jobs}
    assert {j.job_id for j in added} == expected_ids


# ---------------------------------------------------------------------------
# Lifecycle: start / pause target only the named instance's job
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_enable_basket_discovery_targets_named_instance():
    runner = _build_runner()
    await _setup_jobs(runner)
    service = runner.basket_strategy_services["basket_strategy_5"]
    service._scheduler = MagicMock()

    runner._enable_basket_discovery("basket_strategy_5")

    job = runner.basket_discovery_jobs["basket_strategy_5"]
    assert job.enabled is True
    service._scheduler.resume_job.assert_called_once_with(
        "basket_discovery:basket_strategy_5"
    )
    service._scheduler.run_job_now.assert_called_once_with(
        "basket_discovery:basket_strategy_5"
    )
    for other_name in ("basket_strategy_3", "basket_strategy_7", "basket_strategy_10"):
        assert runner.basket_discovery_jobs[other_name].enabled is False


@pytest.mark.asyncio
async def test_disable_basket_discovery_targets_named_instance():
    runner = _build_runner()
    await _setup_jobs(runner)
    service = runner.basket_strategy_services["basket_strategy_7"]
    service._scheduler = MagicMock()
    for name in runner.basket_discovery_jobs:
        runner.basket_discovery_jobs[name].enabled = True

    runner._disable_basket_discovery("basket_strategy_7")

    assert runner.basket_discovery_jobs["basket_strategy_7"].enabled is False
    service._scheduler.pause_job.assert_called_once_with(
        "basket_discovery:basket_strategy_7"
    )
    for other_name in ("basket_strategy_3", "basket_strategy_5", "basket_strategy_10"):
        assert runner.basket_discovery_jobs[other_name].enabled is True


@pytest.mark.asyncio
async def test_pause_all_strategies_pauses_every_basket_job():
    runner = _build_runner()
    await _setup_jobs(runner)
    for service in runner.basket_strategy_services.values():
        service._scheduler = MagicMock()
        service._armed = True
        service._mark_running()

    await runner.pause_all_strategies()
    await asyncio.sleep(0)

    paused_ids = set()
    for service in runner.basket_strategy_services.values():
        for c in service._scheduler.pause_job.call_args_list:
            paused_ids.add(c.args[0])
    for size in (3, 5, 7, 10):
        assert f"basket_discovery:basket_strategy_{size}" in paused_ids
    for job in runner.basket_discovery_jobs.values():
        assert job.enabled is False


@pytest.mark.asyncio
async def test_enable_missing_job_is_safe():
    """Enabling a name with no job logs a warning and does not raise."""
    runner = _build_runner()
    await _setup_jobs(runner)

    runner._enable_basket_discovery("basket_strategy_99")  # not present


# ---------------------------------------------------------------------------
# Config resolver: per-name lookup + default fallback
# ---------------------------------------------------------------------------


def test_basket_discovery_config_resolves_per_name():
    runner = _build_runner()
    cfg = runner._basket_discovery_config("basket_strategy_7")
    assert cfg.basket_size == 7
    assert cfg.universe == "top25"


def test_basket_discovery_config_falls_back_to_default():
    """A missing entry falls back to a default ``BasketDiscoveryConfig``
    (basket_size=3) and logs a warning — the misconfiguration is loud
    (the runner uses loguru, so we patch the module logger to assert)."""
    runner = _build_runner()
    with patch("src.runner.logger") as mock_logger:
        cfg = runner._basket_discovery_config("basket_strategy_99")
    assert cfg.basket_size == 3  # default
    assert mock_logger.warning.called
    warn_msg = mock_logger.warning.call_args[0][0]
    assert "basket_strategy_99" in warn_msg
