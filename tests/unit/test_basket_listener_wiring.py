"""BasketService registers basket events on the event bus (ADR-017 D6)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.position_manager import BasePositionManager
from src.services.basket_service import BasketService
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.services.event_bus import EventType
from tests.unit.trading_service_helpers import make_mock_event_bus_service


def _make_basket_strategy(strategy_name: str = "basket_strategy_3") -> BasketStrategyService:
    return BasketStrategyService(
        strategy_name,
        BasketStrategyConfig(),
        position_manager=AsyncMock(spec=BasePositionManager),
        event_bus_service=make_mock_event_bus_service(),
        db_pool=MagicMock(),
    )


@pytest.mark.asyncio
async def test_on_start_registers_baskets_updated_listener():
    strategy = _make_basket_strategy()
    strategy._armed = True
    strategy.basket_service.bootstrap = AsyncMock()

    await strategy.basket_service.on_start()

    event_types = {
        call.args[1]
        for call in strategy.basket_service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.BASKETS_UPDATED in event_types


@pytest.mark.asyncio
async def test_on_start_registers_baskets_invalidate_listener():
    strategy = _make_basket_strategy()
    strategy._armed = True
    strategy.basket_service.bootstrap = AsyncMock()

    await strategy.basket_service.on_start()

    event_types = {
        call.args[1]
        for call in strategy.basket_service._event_bus_service.add_listener.call_args_list
    }
    assert EventType.BASKETS_INVALIDATE in event_types


@pytest.mark.asyncio
async def test_on_start_registers_basket_listeners_for_multiple_instances():
    strategies = {
        name: _make_basket_strategy(name)
        for name in ("basket_strategy_3", "basket_strategy_5", "basket_strategy_10")
    }
    for strategy in strategies.values():
        strategy._armed = True
        strategy.basket_service.bootstrap = AsyncMock()
        await strategy.basket_service.on_start()

    for name, strategy in strategies.items():
        event_types = {
            call.args[1]
            for call in strategy.basket_service._event_bus_service.add_listener.call_args_list
        }
        assert EventType.BASKETS_UPDATED in event_types, name
        assert EventType.BASKETS_INVALIDATE in event_types, name


@pytest.mark.asyncio
async def test_on_start_uses_basket_service_event_handlers():
    strategy = _make_basket_strategy()
    strategy._armed = True
    strategy.basket_service.bootstrap = AsyncMock()

    await strategy.basket_service.on_start()

    handlers = {
        call.args[2]
        for call in strategy.basket_service._event_bus_service.add_listener.call_args_list
    }
    assert strategy.basket_service._on_baskets_updated_event in handlers
    assert strategy.basket_service._on_baskets_invalidate_event in handlers
    assert strategy.basket_service._on_symbols_untradeable_event in handlers


def test_register_all_callbacks_is_noop_for_basket_services():
    """Runner no longer wires basket streams via Redis consumers."""
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())
    runner.trading_service = MagicMock()
    runner.position_monitor = MagicMock()
    runner.basket_strategy_services = {
        "basket_strategy_3": _make_basket_strategy(),
    }

    runner._register_all_callbacks()

    assert not hasattr(
        runner.basket_strategy_services["basket_strategy_3"], "consumer"
    )
