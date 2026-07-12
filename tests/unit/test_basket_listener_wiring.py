"""BasketStrategyService registers basket events on the event bus (ADR-017 D6)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.position_manager import BasePositionManager
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.services.event_bus import EventType
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def _make_basket_service(strategy_name: str = "basket_strategy_3") -> BasketStrategyService:
    return BasketStrategyService(
        strategy_name,
        BasketStrategyConfig(),
        position_manager=AsyncMock(spec=BasePositionManager),
        event_bus_service=make_mock_event_bus_service(),
        db_pool=MagicMock(),
        exchange_client=MagicMock(),
        process_pool=MagicMock(),
        scheduler=MagicMock(),
        discovery_config=MagicMock(basket_size=3),
    )


def _build_runner():
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())
    runner.trading_service = MagicMock()
    runner.risk_manager = MagicMock()
    runner.basket_strategy_services = {}
    return runner


@pytest.mark.asyncio
async def test_on_start_registers_baskets_updated_listener():
    service = _make_basket_service()
    service.basket_manager.bootstrap = AsyncMock()

    await service.on_start()

    event_types = {
        call.args[1] for call in service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.BASKETS_UPDATED in event_types


@pytest.mark.asyncio
async def test_on_start_registers_baskets_invalidate_listener():
    service = _make_basket_service()
    service.basket_manager.bootstrap = AsyncMock()

    await service.on_start()

    event_types = {
        call.args[1] for call in service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.BASKETS_INVALIDATE in event_types


@pytest.mark.asyncio
async def test_on_start_registers_basket_listeners_for_multiple_instances():
    services = {
        name: _make_basket_service(name)
        for name in ("basket_strategy_3", "basket_strategy_5", "basket_strategy_10")
    }
    for service in services.values():
        service.basket_manager.bootstrap = AsyncMock()
        await service.on_start()

    for name, service in services.items():
        event_types = {
            call.args[1]
            for call in service._event_bus_service.add_listener.call_args_list
        }
        assert EventType.BASKETS_UPDATED in event_types, name
        assert EventType.BASKETS_INVALIDATE in event_types, name


@pytest.mark.asyncio
async def test_on_start_uses_the_strategy_callback_handlers():
    service = _make_basket_service()
    service.basket_manager.bootstrap = AsyncMock()

    await service.on_start()

    handlers = {
        call.args[2]
        for call in service._event_bus_service.add_listener.call_args_list
    }
    assert service._on_baskets_updated_event in handlers
    assert service._on_baskets_invalidate_event in handlers


def test_register_all_callbacks_is_noop_for_basket_services():
    """Runner no longer wires basket streams via Redis consumers."""
    runner = _build_runner()
    runner.basket_strategy_services = {
        "basket_strategy_3": _make_basket_service(),
    }

    runner._register_all_callbacks()

    # No exception and no consumer wiring expected on the service.
    assert not hasattr(runner.basket_strategy_services["basket_strategy_3"], "consumer")
