"""Unit tests for :class:`MarketCollectorService`."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventType
from src.services.event_bus.market_symbols import market_symbols_payload
from src.services.market_collector_service import CollectorState
from tests.unit.market_collector_helpers import make_market_collector_service


@pytest.mark.asyncio
async def test_on_start_registers_symbol_listener_and_marks_standby() -> None:
    service = make_market_collector_service()
    service.restart = AsyncMock()

    await service.on_start()

    service.restart.assert_awaited_once()
    assert service.state == CollectorState.RUNNING_STANDBY
    assert len(service._listeners) == 1

    service.stop_collection = AsyncMock()
    await service.on_stop()
    service.stop_collection.assert_awaited_once()


@pytest.mark.asyncio
async def test_on_start_marks_collecting_when_symbol_demand_exists() -> None:
    service = make_market_collector_service()
    service._symbol_demands = {"basket_strategy_3": {"BTCUSDT"}}
    service._exchange_ws_client.watch_ticker = AsyncMock(return_value=None)
    service._exchange_ws_client.close = AsyncMock()

    await service.on_start()

    assert service.state == CollectorState.RUNNING_COLLECTING


@pytest.mark.asyncio
async def test_market_symbols_updated_restarts_collection() -> None:
    service = make_market_collector_service()
    service.update_symbols = AsyncMock()

    payload = market_symbols_payload(
        strategy_name="basket_strategy_3",
        symbols=["BTCUSDT", "ETHUSDT"],
    )
    await service._on_market_symbols_updated(payload)

    service.update_symbols.assert_awaited_once_with(["BTCUSDT", "ETHUSDT"])


@pytest.mark.asyncio
async def test_collect_required_symbols_unions_all_registered_sources() -> None:
    service = make_market_collector_service()
    service._symbol_demands = {
        "basket_strategy_3": {"BTCUSDT"},
        "position_monitor": {"ETHUSDT"},
    }

    assert service.collect_required_symbols() == {"BTCUSDT", "ETHUSDT"}


@pytest.mark.asyncio
async def test_empty_symbol_update_removes_source() -> None:
    service = make_market_collector_service()
    service._symbol_demands = {"basket_strategy_3": {"BTCUSDT"}}
    service.restart = AsyncMock()

    payload = market_symbols_payload(strategy_name="basket_strategy_3", symbols=[])
    await service._on_market_symbols_updated(payload)

    assert "basket_strategy_3" not in service._symbol_demands
    service.restart.assert_awaited_once()


@pytest.mark.asyncio
async def test_publish_tick_uses_event_bus() -> None:
    event_bus = MagicMock()
    event_bus.publish = AsyncMock()
    event_bus.add_listener = MagicMock(
        side_effect=lambda name, event_type, handler: MagicMock(
            name=name, event_type=event_type, handler=handler
        )
    )
    event_bus.remove_listener = MagicMock()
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
