"""Unit tests for :class:`BasketStrategyService`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventType
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.strategies.base_strategy import StrategyState
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def _make_service() -> BasketStrategyService:
    return BasketStrategyService(
        "basket_strategy_3",
        BasketStrategyConfig(),
        position_manager=MagicMock(),
        event_bus_service=make_mock_event_bus_service(),
        db_pool=MagicMock(),
    )


@pytest.mark.asyncio
async def test_should_start_false_until_armed() -> None:
    service = _make_service()
    assert await service.should_start() is False


@pytest.mark.asyncio
async def test_arm_and_start_starts_strategy_listeners() -> None:
    service = _make_service()
    service.basket_service.bootstrap = AsyncMock()

    await service.arm_and_start()

    assert service._armed is True
    assert service.state == StrategyState.RUNNING_FULL
    assert service.is_running is True
    event_types = {
        call.args[1] for call in service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.MARKET_TICK in event_types
    assert EventType.POSITION_CLOSED in event_types
    basket_event_types = {
        call.args[1]
        for call in service.basket_service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.BASKETS_UPDATED in basket_event_types
    assert EventType.BASKETS_INVALIDATE in basket_event_types
    assert EventType.SYMBOLS_UNTRADEABLE in basket_event_types
    assert service.basket_service.is_running is True


@pytest.mark.asyncio
async def test_disarm_and_stop_stops_strategy_listeners() -> None:
    service = _make_service()
    service.basket_service.bootstrap = AsyncMock()

    await service.arm_and_start()
    await service.disarm_and_stop()

    assert service._armed is False
    assert service.is_running is False
    assert service.basket_service.is_running is False
    assert service._event_bus_service.remove_listener.call_count >= 1


def test_on_start_registers_strategy_event_listeners() -> None:
    service = _make_service()

    import asyncio

    asyncio.run(service.on_start())

    event_types = {
        call.args[1] for call in service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.MARKET_TICK in event_types
    assert EventType.POSITION_CLOSED in event_types
    assert EventType.BASKETS_UPDATED not in event_types
    assert EventType.BASKETS_INVALIDATE not in event_types
    assert EventType.SYMBOLS_UNTRADEABLE not in event_types


def test_basket_strategy_service_is_manually_started() -> None:
    service = _make_service()
    assert service.manually_started is True


def test_run_exit_only_moves_to_exit_only_mode() -> None:
    service = _make_service()
    service.start_listening()

    service.run_exit_only()

    assert service.state == StrategyState.RUNNING_EXIT_ONLY
    assert service.can_open_positions is False
    assert service.can_close_positions is True


def test_run_full_moves_back_to_full_mode() -> None:
    service = _make_service()
    service.start_listening()
    service.run_exit_only()

    service.run_full()

    assert service.state == StrategyState.RUNNING_FULL
    assert service.can_open_positions is True


def test_run_exit_only_noop_when_stopped() -> None:
    service = _make_service()

    service.run_exit_only()

    assert service.state == StrategyState.STOPPED
