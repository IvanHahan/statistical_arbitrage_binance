"""Unit tests for :class:`BasketStrategyService`."""

from __future__ import annotations

from tests.unit.conftest import published_trade_signals, published_trading_unlocks
from unittest.mock import MagicMock

import pytest

from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.services.service import ServiceState


def _make_service() -> BasketStrategyService:
    scheduler = MagicMock()
    return BasketStrategyService(
        "basket_strategy_3",
        BasketStrategyConfig(),
        position_manager=MagicMock(),
        consumer=MagicMock(),
        publisher=MagicMock(),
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
    service.start_listening = MagicMock()
    service._scheduler = MagicMock()

    await service.arm_and_start()

    assert service._armed is True
    assert service.state == ServiceState.RUNNING
    service.start_listening.assert_called_once()
    assert service._discovery_job.enabled is True
    service._scheduler.resume_job.assert_called_once_with(
        "basket_discovery:basket_strategy_3"
    )
    service._scheduler.run_job_now.assert_called_once_with(
        "basket_discovery:basket_strategy_3"
    )


@pytest.mark.asyncio
async def test_disarm_and_stop_stops_strategy_and_disables_discovery() -> None:
    service = _make_service()
    service._armed = True
    service._mark_running()
    service.stop_listening = MagicMock()
    service._scheduler = MagicMock()
    service._discovery_job.enabled = True

    await service.disarm_and_stop()

    assert service._armed is False
    service.stop_listening.assert_called_once()
    assert service._discovery_job.enabled is False
    service._scheduler.pause_job.assert_called_once_with(
        "basket_discovery:basket_strategy_3"
    )


def test_register_callbacks_wires_basket_streams() -> None:
    service = _make_service()
    consumer = service.consumer

    service.register_callbacks()

    stream_keys = {c.args[0] for c in consumer.register_callback.call_args_list}
    assert "baskets:updated" in stream_keys
    assert "baskets:invalidate" in stream_keys
