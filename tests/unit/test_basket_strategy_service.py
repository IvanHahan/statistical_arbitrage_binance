"""Unit tests for :class:`BasketStrategyService`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventType
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.services.service import ServiceState
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def _make_service() -> BasketStrategyService:
    scheduler = MagicMock()
    return BasketStrategyService(
        "basket_strategy_3",
        BasketStrategyConfig(),
        position_manager=MagicMock(),
        event_bus_service=make_mock_event_bus_service(),
        db_pool=MagicMock(),
        exchange_client=MagicMock(),
        process_pool=MagicMock(),
        scheduler=scheduler,
        discovery_config=MagicMock(basket_size=3),
    )


@pytest.mark.asyncio
async def test_should_start_false_until_armed() -> None:
    service = _make_service()
    assert await service.should_start() is False


@pytest.mark.asyncio
async def test_arm_and_start_starts_strategy_and_enables_discovery() -> None:
    service = _make_service()
    service.basket_manager.bootstrap = AsyncMock()
    service._scheduler = MagicMock()

    await service.arm_and_start()

    assert service._armed is True
    assert service.state == ServiceState.RUNNING
    assert service.is_listening is True
    assert service._discovery_job.enabled is True
    service._scheduler.resume_job.assert_called_once_with(
        "basket_discovery:basket_strategy_3"
    )
    service._scheduler.run_job_now.assert_called_once_with(
        "basket_discovery:basket_strategy_3"
    )
    event_types = {
        call.args[1] for call in service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.MARKET_TICK in event_types
    assert EventType.BASKETS_UPDATED in event_types
    assert EventType.BASKETS_INVALIDATE in event_types


@pytest.mark.asyncio
async def test_disarm_and_stop_stops_strategy_and_disables_discovery() -> None:
    service = _make_service()
    service.basket_manager.bootstrap = AsyncMock()
    service._scheduler = MagicMock()

    await service.arm_and_start()
    await service.disarm_and_stop()

    assert service._armed is False
    assert service.is_listening is False
    assert service._discovery_job.enabled is False
    service._scheduler.pause_job.assert_called_once_with(
        "basket_discovery:basket_strategy_3"
    )
    assert service._event_bus_service.remove_listener.call_count >= 1


def test_on_start_registers_basket_event_listeners() -> None:
    service = _make_service()
    service.basket_manager.bootstrap = AsyncMock()

    import asyncio

    asyncio.run(service.on_start())

    event_types = {
        call.args[1] for call in service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.BASKETS_UPDATED in event_types
    assert EventType.BASKETS_INVALIDATE in event_types
    assert EventType.POSITION_CLOSED in event_types
    assert EventType.SYMBOLS_UNTRADEABLE in event_types
