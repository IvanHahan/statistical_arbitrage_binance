"""Unit tests for :class:`MarketCollectorService`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.services.event_bus import EventType
from src.services.market_collector_service import CollectorState
from tests.unit.market_collector_helpers import make_market_collector_service


@pytest.mark.asyncio
async def test_on_start_syncs_symbols_starts_rediscovery_and_marks_standby() -> None:
    service = make_market_collector_service()
    service.restart = AsyncMock()

    with patch.object(service, "_rediscovery_loop", new=AsyncMock()):
        await service.on_start()

    service.restart.assert_awaited_once()
    assert service.state == CollectorState.RUNNING_STANDBY
    assert service._rediscovery_task is not None

    service.stop_collection = AsyncMock()
    await service.on_stop()
    service.stop_collection.assert_awaited_once()


@pytest.mark.asyncio
async def test_on_start_marks_collecting_when_symbols_present() -> None:
    service = make_market_collector_service()
    service._position_crud.get_symbols_for_active_positions = AsyncMock(
        return_value=["BTCUSDT"]
    )
    service._exchange_ws_client.watch_ticker = AsyncMock(return_value=None)
    service._exchange_ws_client.close = AsyncMock()

    with patch.object(service, "_rediscovery_loop", new=AsyncMock()):
        await service.on_start()

    assert service.state == CollectorState.RUNNING_COLLECTING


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
