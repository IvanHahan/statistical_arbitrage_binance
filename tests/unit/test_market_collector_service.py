"""Unit tests for :class:`MarketCollectorService`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventType
from src.services.service import ServiceState
from tests.unit.market_collector_helpers import make_market_collector_service


@pytest.mark.asyncio
async def test_should_start_false_when_symbols_empty() -> None:
    service = make_market_collector_service()
    assert await service.should_start() is False


@pytest.mark.asyncio
async def test_should_start_true_when_symbols_present() -> None:
    service = make_market_collector_service()
    service.symbols = ["BTCUSDT"]
    assert await service.should_start() is True


@pytest.mark.asyncio
async def test_on_start_starts_collection_and_marks_running() -> None:
    service = make_market_collector_service()
    service.symbols = ["BTCUSDT"]
    service.start_collection = AsyncMock()

    await service.on_start()

    service.start_collection.assert_awaited_once()
    assert service.state == ServiceState.RUNNING

    service.stop_collection = AsyncMock()
    await service.on_stop()
    service.stop_collection.assert_awaited_once()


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
