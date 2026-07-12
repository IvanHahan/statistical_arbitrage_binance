"""Unit tests for :class:`MarketCollectorControllerService`."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from src.services.service import ServiceState
from tests.unit.market_collector_helpers import make_market_collector_controller


@pytest.mark.asyncio
async def test_should_start_false_when_no_active_positions() -> None:
    controller = make_market_collector_controller()
    controller._position_crud.has_active_positions = AsyncMock(return_value=False)
    assert await controller.should_start() is False


@pytest.mark.asyncio
async def test_should_start_true_when_active_positions_exist() -> None:
    controller = make_market_collector_controller()
    controller._position_crud.has_active_positions = AsyncMock(return_value=True)
    assert await controller.should_start() is True


@pytest.mark.asyncio
async def test_on_start_restarts_collector_and_marks_running() -> None:
    controller = make_market_collector_controller()
    controller.restart = AsyncMock()
    controller.market_collector.stop_collection = AsyncMock()

    with patch.object(controller, "_rediscovery_loop", new=AsyncMock()):
        await controller.on_start()

    controller.restart.assert_awaited_once()
    assert controller.state == ServiceState.RUNNING
    assert controller._rediscovery_task is not None

    await controller.on_stop()
    controller.market_collector.stop_collection.assert_awaited_once()
