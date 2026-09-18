"""IBKR RTH session gate: skip_state + basket entry blocking."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.basket_discovery.models import DiscoveredBasket
from src.jobs.base import JobState
from src.jobs.basket_discovery import BasketDiscoveryJob
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.strategies.agent_strategy import AgentStrategy, AgentStrategyConfig
from src.utils.market_hours import TradingSessionConfig
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def _session_cfg() -> TradingSessionConfig:
    return TradingSessionConfig(
        enabled=True,
        timezone="America/New_York",
        weekdays=[0, 1, 2, 3, 4],
        open="09:30",
        close="16:00",
        agent_run="10:00",
        discovery_hours="10-15",
    )


# ----------------------------------------------------------------------
# AgentStrategy.skip_state
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_skip_state_blocked_market_hours():
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    strategy = AgentStrategy(
        config=AgentStrategyConfig(profile="equity_ibkr", max_positions=2),
        position_crud=crud,
        strategy_name="agent_ibkr",
        trading_session=_session_cfg(),
    )
    strategy.start_listening()
    with patch(
        "src.strategies.agent_strategy.is_session_open",
        return_value=False,
    ):
        assert await strategy.skip_state() == JobState.BLOCKED_MARKET_HOURS
    crud.get_active_positions.assert_not_awaited()


@pytest.mark.asyncio
async def test_agent_skip_state_open_then_capacity():
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[MagicMock(), MagicMock()])
    strategy = AgentStrategy(
        config=AgentStrategyConfig(profile="equity_ibkr", max_positions=2),
        position_crud=crud,
        strategy_name="agent_ibkr",
        trading_session=_session_cfg(),
    )
    strategy.start_listening()
    with patch(
        "src.strategies.agent_strategy.is_session_open",
        return_value=True,
    ):
        assert await strategy.skip_state() == JobState.BLOCKED_ACTIVE


@pytest.mark.asyncio
async def test_agent_skip_state_disarmed_before_hours():
    strategy = AgentStrategy(
        config=AgentStrategyConfig(profile="equity_ibkr", max_positions=2),
        position_crud=MagicMock(),
        strategy_name="agent_ibkr",
        trading_session=_session_cfg(),
    )
    # Still paused/disarmed by default
    assert await strategy.skip_state() == JobState.BLOCKED_STRATEGY


# ----------------------------------------------------------------------
# BasketDiscoveryJob.skip_state
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_discovery_skip_state_blocked_market_hours():
    strategy = MagicMock()
    strategy.strategy_name = "basket_strategy_3"
    strategy.is_running = True
    job = BasketDiscoveryJob(
        strategy=strategy,
        trading_session=_session_cfg(),
    )
    with patch(
        "src.jobs.basket_discovery.is_session_open",
        return_value=False,
    ):
        assert await job.skip_state() == JobState.BLOCKED_MARKET_HOURS


@pytest.mark.asyncio
async def test_discovery_skip_state_open_when_empty():
    strategy = MagicMock()
    strategy.strategy_name = "basket_strategy_3"
    strategy.is_running = True
    crud = MagicMock()
    crud.get_active_baskets = AsyncMock(return_value=[])
    job = BasketDiscoveryJob(
        strategy=strategy,
        crud=crud,
        trading_session=_session_cfg(),
    )
    with patch(
        "src.jobs.basket_discovery.is_session_open",
        return_value=True,
    ):
        assert await job.skip_state() is None


# ----------------------------------------------------------------------
# BasketStrategyService entry gate
# ----------------------------------------------------------------------


def _make_basket() -> DiscoveredBasket:
    now = datetime.now(timezone.utc)
    return DiscoveredBasket(
        assets=("AAPL", "MSFT", "GOOG"),
        cointegrating_vector=(1.0, -0.5, -0.5),
        spread_mean=0.0,
        spread_std=0.01,
        half_life_hours=5.0,
        trace_pvalue=0.03,
        correlation=0.85,
        discovered_at=now,
        expires_at=now + timedelta(hours=48),
        lookback_days=30,
    )


@pytest.mark.asyncio
async def test_basket_skips_entries_when_session_closed():
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    service = BasketStrategyService(
        "basket_strategy_3",
        BasketStrategyConfig(zscore_entry=2.0, max_positions=1),
        position_crud=crud,
        event_bus_service=make_mock_event_bus_service(),
        db_pool=MagicMock(),
        trading_session=_session_cfg(),
    )
    service.start_listening()
    basket = _make_basket()
    service._baskets[basket.assets] = basket
    for asset, price in zip(basket.assets, (100.0, 200.0, 150.0)):
        service.prices[asset] = price

    managed = AsyncMock()
    service._manage_entries = managed
    service._manage_exits = AsyncMock()

    with patch(
        "src.services.basket_strategy_service.is_session_open",
        return_value=False,
    ):
        await service.process_basket(basket)

    managed.assert_not_awaited()
    service._manage_exits.assert_awaited()


@pytest.mark.asyncio
async def test_basket_entries_when_session_open():
    crud = MagicMock()
    crud.get_active_positions = AsyncMock(return_value=[])
    service = BasketStrategyService(
        "basket_strategy_3",
        BasketStrategyConfig(zscore_entry=0.0, max_positions=1),
        position_crud=crud,
        event_bus_service=make_mock_event_bus_service(),
        db_pool=MagicMock(),
        trading_session=_session_cfg(),
    )
    service.start_listening()
    basket = _make_basket()
    service._baskets[basket.assets] = basket
    for asset, price in zip(basket.assets, (100.0, 200.0, 150.0)):
        service.prices[asset] = price

    managed = AsyncMock()
    service._manage_entries = managed
    service._manage_exits = AsyncMock()

    with patch(
        "src.services.basket_strategy_service.is_session_open",
        return_value=True,
    ):
        await service.process_basket(basket)

    managed.assert_awaited()


def test_basket_metrics_expose_session_fields():
    service = BasketStrategyService(
        "basket_strategy_3",
        BasketStrategyConfig(),
        position_crud=MagicMock(),
        event_bus_service=make_mock_event_bus_service(),
        db_pool=MagicMock(),
        trading_session=_session_cfg(),
    )
    service.start_listening()
    with patch(
        "src.services.basket_strategy_service.is_session_open",
        return_value=False,
    ):
        metrics = service.get_metrics()
    assert metrics["session_open"] is False
    assert metrics["entries_blocked_reason"] == "market_hours"
    assert metrics["next_session_open"] is not None
