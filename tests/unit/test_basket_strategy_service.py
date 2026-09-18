"""Unit tests for :class:`BasketStrategyService`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventType
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.strategies.continuous_strategy import StrategyState
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def _make_service() -> BasketStrategyService:
    return BasketStrategyService(
        "basket_strategy_3",
        BasketStrategyConfig(),
        position_crud=MagicMock(),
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
    service.reload_baskets = AsyncMock()

    await service.arm_and_start()

    assert service._armed is True
    assert service.state == StrategyState.RUNNING_FULL
    assert service.is_running is True
    event_types = {
        call.args[1] for call in service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.MARKET_TICK in event_types
    assert EventType.POSITION_CLOSED in event_types
    assert EventType.BASKETS_UPDATED in event_types
    assert EventType.BASKETS_INVALIDATE in event_types
    assert EventType.SYMBOLS_UNTRADEABLE in event_types
    service._event_bus_service.publish.assert_awaited()
    publish_calls = [
        call
        for call in service._event_bus_service.publish.await_args_list
        if call.args[0] == EventType.MARKET_SYMBOLS_UPDATED
    ]
    assert publish_calls


@pytest.mark.asyncio
async def test_disarm_and_stop_clears_market_symbol_demand() -> None:
    service = _make_service()
    service.reload_baskets = AsyncMock()

    await service.arm_and_start()
    await service.disarm_and_stop()

    publish_calls = [
        call
        for call in service._event_bus_service.publish.await_args_list
        if call.args[0] == EventType.MARKET_SYMBOLS_UPDATED
    ]
    assert publish_calls
    _, payload = publish_calls[-1].args
    assert '"symbols": []' in payload["data"]


@pytest.mark.asyncio
async def test_disarm_and_stop_stops_strategy_listeners() -> None:
    service = _make_service()
    service.reload_baskets = AsyncMock()

    await service.arm_and_start()
    await service.disarm_and_stop()

    assert service._armed is False
    assert service.is_running is False
    assert service._event_bus_service.remove_listener.call_count >= 1


@pytest.mark.asyncio
async def test_on_start_registers_all_event_listeners() -> None:
    service = _make_service()
    service.reload_baskets = AsyncMock()

    await service.on_start()

    event_types = {
        call.args[1] for call in service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.MARKET_TICK in event_types
    assert EventType.POSITION_CLOSED in event_types
    assert EventType.BASKETS_UPDATED in event_types
    assert EventType.BASKETS_INVALIDATE in event_types
    assert EventType.SYMBOLS_UNTRADEABLE in event_types


def test_basket_strategy_service_is_manually_started() -> None:
    service = _make_service()
    assert service.manually_started is True


def test_run_exit_only_moves_to_exit_only_mode() -> None:
    service = _make_service()
    service.start_listening()

    service.run_exit_only()

    assert service.running_mode == "exit_only"
    assert service.can_open_positions is False
    assert service.can_close_positions is True


def test_run_full_restores_full_mode() -> None:
    service = _make_service()
    service.start_listening()
    service.run_exit_only()

    service.run_full()

    assert service.running_mode == "full"
    assert service.can_open_positions is True
    assert service.can_close_positions is True


@pytest.mark.asyncio
async def test_arm_and_start_resumes_bound_discovery_job() -> None:
    service = _make_service()
    service.reload_baskets = AsyncMock()
    scheduler = MagicMock()
    service.bind_discovery_job(scheduler, "basket_discovery:basket_strategy_3")

    await service.arm_and_start()

    scheduler.resume_job.assert_called_once_with(
        "basket_discovery:basket_strategy_3"
    )


@pytest.mark.asyncio
async def test_disarm_and_stop_pauses_bound_discovery_job() -> None:
    service = _make_service()
    service.reload_baskets = AsyncMock()
    scheduler = MagicMock()
    service.bind_discovery_job(scheduler, "basket_discovery:basket_strategy_3")

    await service.arm_and_start()
    scheduler.reset_mock()
    await service.disarm_and_stop()

    scheduler.pause_job.assert_called_once_with(
        "basket_discovery:basket_strategy_3"
    )


@pytest.mark.asyncio
async def test_arm_without_bound_discovery_does_not_touch_scheduler() -> None:
    service = _make_service()
    service.reload_baskets = AsyncMock()
    await service.arm_and_start()
    await service.disarm_and_stop()
    assert service._scheduler is None
