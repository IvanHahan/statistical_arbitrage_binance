"""Unit tests for ``BasketDiscoveryJob.should_run`` / ``skip_state`` gates."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.jobs.base import JobState
from src.jobs.basket_discovery import BasketDiscoveryJob


def _strategy(*, running: bool) -> MagicMock:
    strategy = MagicMock()
    strategy.strategy_name = "basket_strategy_3"
    strategy.is_running = running
    return strategy


@pytest.mark.asyncio
async def test_skip_state_blocked_strategy_when_missing():
    job = BasketDiscoveryJob(strategy_name="basket_strategy_3")
    assert await job.skip_state() == JobState.BLOCKED_STRATEGY
    assert await job.should_run() is False


@pytest.mark.asyncio
async def test_skip_state_blocked_strategy_when_not_running():
    job = BasketDiscoveryJob(strategy=_strategy(running=False))
    assert await job.skip_state() == JobState.BLOCKED_STRATEGY
    assert await job.should_run() is False


@pytest.mark.asyncio
async def test_skip_state_none_when_no_baskets():
    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[])

    job = BasketDiscoveryJob(
        strategy=_strategy(running=True),
        crud=crud,
    )
    assert await job.skip_state() is None
    assert await job.should_run() is True


@pytest.mark.asyncio
async def test_skip_state_none_when_all_baskets_expired():
    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[])

    job = BasketDiscoveryJob(
        strategy=_strategy(running=True),
        crud=crud,
    )
    assert await job.skip_state() is None
    assert await job.should_run() is True


@pytest.mark.asyncio
async def test_skip_state_blocked_active_when_any_baskets():
    """Do not rediscover / top up while any active baskets remain."""
    from src.basket_discovery.models import BasketDiscoveryConfig

    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[MagicMock()])

    job = BasketDiscoveryJob(
        strategy=_strategy(running=True),
        crud=crud,
        discovery_config=BasketDiscoveryConfig(max_baskets=12),
    )
    assert await job.skip_state() == JobState.BLOCKED_ACTIVE
    assert await job.should_run() is False


@pytest.mark.asyncio
async def test_skip_state_blocked_active_at_max_baskets():
    from src.basket_discovery.models import BasketDiscoveryConfig

    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[MagicMock()] * 12)

    job = BasketDiscoveryJob(
        strategy=_strategy(running=True),
        crud=crud,
        discovery_config=BasketDiscoveryConfig(max_baskets=12),
    )
    assert await job.skip_state() == JobState.BLOCKED_ACTIVE
    assert await job.should_run() is False


@pytest.mark.asyncio
async def test_skip_state_expires_excluded_then_runs():
    """Excluded-symbol baskets are soft-expired so discovery can refill."""
    from src.basket_discovery.models import BasketDiscoveryConfig

    toxic = MagicMock()
    toxic.assets = ("BTCUSDT", "STXUSDT", "ETHUSDT")
    crud = MagicMock()
    # First call (expire pass) returns toxic; second (gate) is empty.
    crud.get_active_baskets = AsyncMock(side_effect=[[toxic], []])
    crud.invalidate_basket = AsyncMock(return_value=1)

    job = BasketDiscoveryJob(
        strategy=_strategy(running=True),
        crud=crud,
        discovery_config=BasketDiscoveryConfig(exclude_symbols=["STXUSDT"]),
    )
    assert await job.skip_state() is None
    crud.invalidate_basket.assert_awaited_once_with(
        "basket_strategy_3", toxic.assets
    )


@pytest.mark.asyncio
async def test_skip_state_skips_db_when_strategy_stopped():
    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[])

    job = BasketDiscoveryJob(
        strategy=_strategy(running=False),
        crud=crud,
    )
    assert await job.skip_state() == JobState.BLOCKED_STRATEGY
    crud.get_active_baskets.assert_not_awaited()
