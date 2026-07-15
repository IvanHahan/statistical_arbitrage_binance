"""Unit tests for ``BasketDiscoveryJob.should_run`` strategy gate."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.jobs.basket_discovery import BasketDiscoveryJob


def _strategy(*, running: bool) -> MagicMock:
    strategy = MagicMock()
    strategy.strategy_name = "basket_strategy_3"
    strategy.is_running = running
    return strategy


@pytest.mark.asyncio
async def test_should_run_false_when_strategy_missing():
    job = BasketDiscoveryJob(strategy_name="basket_strategy_3")
    assert await job.should_run() is False


@pytest.mark.asyncio
async def test_should_run_false_when_strategy_not_running():
    job = BasketDiscoveryJob(strategy=_strategy(running=False))
    assert await job.should_run() is False


@pytest.mark.asyncio
async def test_should_run_checks_db_only_after_strategy_running():
    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[])
    crud.get_basket_count = AsyncMock(return_value=0)

    job = BasketDiscoveryJob(
        strategy=_strategy(running=True),
        crud=crud,
    )
    assert await job.should_run() is True
    crud.get_active_baskets.assert_awaited_once()
    crud.get_basket_count.assert_awaited_once()


@pytest.mark.asyncio
async def test_should_run_skips_db_when_strategy_stopped():
    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[])
    crud.get_basket_count = AsyncMock(return_value=0)

    job = BasketDiscoveryJob(
        strategy=_strategy(running=False),
        crud=crud,
    )
    assert await job.should_run() is False
    crud.get_active_baskets.assert_not_awaited()
    crud.get_basket_count.assert_not_awaited()
