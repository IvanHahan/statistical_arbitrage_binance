"""Unit tests for :class:`RedisEventBusService`."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.services.event_bus import EventBus, RedisEventBus, get_bus, reset_bus
from src.services.event_bus.service import RedisEventBusService
from src.services.redis_service import RedisService
from src.services.service import ServiceStatus


def _build_service(*, connected: bool = True) -> RedisEventBusService:
    raw_redis = MagicMock() if connected else None
    wrapper = MagicMock()
    wrapper.client = raw_redis
    redis_service = RedisService(wrapper)
    redis_service._status = ServiceStatus.RUNNING  # noqa: SLF001
    return RedisEventBusService(redis_service)


@pytest.fixture(autouse=True)
def _reset_bus_singleton() -> None:
    reset_bus()
    yield
    reset_bus()


@pytest.mark.asyncio
async def test_start_installs_redis_bus_singleton() -> None:
    service = _build_service()
    fake_bus = MagicMock(spec=RedisEventBus)

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=fake_bus,
    ):
        await service.start()

    assert get_bus() is fake_bus
    assert service.bus is fake_bus
    assert service.status == ServiceStatus.RUNNING


@pytest.mark.asyncio
async def test_start_raises_when_redis_not_connected() -> None:
    service = _build_service(connected=False)

    with pytest.raises(RuntimeError, match="Redis client not connected"):
        await service.start()


@pytest.mark.asyncio
async def test_stop_drains_bus_and_resets_singleton() -> None:
    service = _build_service()
    fake_bus = MagicMock(spec=RedisEventBus)
    fake_bus.aclose = AsyncMock()

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=fake_bus,
    ):
        await service.start()
        await service.stop()

    fake_bus.aclose.assert_awaited_once()
    assert service.status == ServiceStatus.STOPPED
    assert isinstance(get_bus(), EventBus)
