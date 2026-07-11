"""Unit tests for :class:`MarketCollectorService`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.services.event_bus import EventType
from src.services.service import ServiceState
from tests.unit.market_collector_helpers import make_market_collector_service


@pytest.mark.asyncio
async def test_should_start_false_before_attach() -> None:
    service = make_market_collector_service(attached=False)
    service._position_crud.has_active_positions = AsyncMock(return_value=True)
    assert await service.should_start() is False


@pytest.mark.asyncio
async def test_should_start_false_when_no_active_positions() -> None:
    service = make_market_collector_service()
    service._position_crud.has_active_positions = AsyncMock(return_value=False)
    assert await service.should_start() is False


@pytest.mark.asyncio
async def test_should_start_false_when_positions_have_no_symbols() -> None:
    service = make_market_collector_service()
    service._position_crud.has_active_positions = AsyncMock(return_value=True)
    service._position_crud.get_symbols_for_active_positions = AsyncMock(
        return_value=[]
    )
    assert await service.should_start() is False


@pytest.mark.asyncio
async def test_should_start_true_when_active_positions_have_symbols() -> None:
    service = make_market_collector_service()
    service._position_crud.has_active_positions = AsyncMock(return_value=True)
    service._position_crud.get_symbols_for_active_positions = AsyncMock(
        return_value=["BTCUSDT"]
    )
    assert await service.should_start() is True


@pytest.mark.asyncio
async def test_on_start_restarts_collector_and_marks_running() -> None:
    service = make_market_collector_service()
    service.restart = AsyncMock()
    service.stop_collection = AsyncMock()

    with patch.object(service, "_rediscovery_loop", new=AsyncMock()):
        await service.on_start()

    service.restart.assert_awaited_once()
    assert service.state == ServiceState.RUNNING
    assert service._rediscovery_task is not None

    await service.on_stop()
    service.stop_collection.assert_awaited_once()


@pytest.mark.asyncio
async def test_attach_wires_strategies() -> None:
    service = make_market_collector_service(attached=False)
    strategies = {"pairs_strategy": MagicMock()}

    service.attach(strategies=strategies)

    assert service._strategies is strategies
    assert service._attached is True


@pytest.mark.asyncio
async def test_publish_tick_uses_event_bus() -> None:
    event_bus = MagicMock()
    event_bus.publish = AsyncMock()
    service = make_market_collector_service(event_bus_service=event_bus)
    from src.domain import TickData

    tick = TickData(
        symbol="BTCUSDT",
        timestamp=1,
        price=1.0,
        volume=1.0,
        bid=1.0,
        ask=1.0,
        bid_volume=1.0,
        ask_volume=1.0,
    )

    await service._publish_tick(tick)

    event_bus.publish.assert_awaited_once_with(
        EventType.MARKET_TICK,
        {"data": tick.model_dump_json()},
    )
