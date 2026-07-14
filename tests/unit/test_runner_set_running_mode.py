"""Unit tests for ``Runner.set_running_mode`` dispatcher."""

from unittest.mock import MagicMock, patch

import pytest

from src.services.registry import ServiceRegistry
from src.strategies.base_strategy import RUNNING_MODE_EXIT_ONLY, RUNNING_MODE_FULL


def _build_runner_with_mocks():
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())

    runner.strategies = {}
    runner.service_registry = ServiceRegistry()
    scheduler = MagicMock()
    scheduler.service_id = "scheduler"
    runner.service_registry.register(scheduler)
    return runner


@pytest.mark.asyncio
async def test_set_running_mode_full_calls_run_full():
    runner = _build_runner_with_mocks()
    strategy = MagicMock()
    runner.strategies["basket_strategy_3"] = strategy

    await runner.set_running_mode("basket_strategy_3", RUNNING_MODE_FULL)

    strategy.run_full.assert_called_once_with()


@pytest.mark.asyncio
async def test_set_running_mode_exit_only_calls_run_exit_only():
    runner = _build_runner_with_mocks()
    strategy = MagicMock()
    runner.strategies["basket_strategy_3"] = strategy

    await runner.set_running_mode("basket_strategy_3", RUNNING_MODE_EXIT_ONLY)

    strategy.run_exit_only.assert_called_once_with()


@pytest.mark.asyncio
async def test_set_running_mode_does_not_touch_scheduler():
    runner = _build_runner_with_mocks()
    strategy = MagicMock()
    runner.strategies["basket_strategy_3"] = strategy

    await runner.set_running_mode("basket_strategy_3", RUNNING_MODE_EXIT_ONLY)

    runner.scheduler.pause_job.assert_not_called()
    runner.scheduler.resume_job.assert_not_called()


@pytest.mark.asyncio
async def test_set_running_mode_on_missing_strategy_is_noop():
    runner = _build_runner_with_mocks()

    await runner.set_running_mode("missing", RUNNING_MODE_FULL)
