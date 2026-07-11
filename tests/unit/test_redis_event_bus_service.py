"""Unit tests for :class:`RedisEventBusService`."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.services.event_bus import EventBus, RedisEventBus, get_bus, reset_bus
from src.services.event_bus.service import RedisEventBusService
from src.services.redis_service import RedisService
from src.services.service import ServiceState


def _build_service(*, connect_ok: bool = True) -> RedisEventBusService:
    wrapper = MagicMock()
    wrapper.connect = AsyncMock(return_value=connect_ok)
    wrapper.is_connected = connect_ok
    wrapper.disconnect = AsyncMock()
    return RedisEventBusService(RedisService(wrapper))


@pytest.fixture(autouse=True)
def _reset_bus_singleton() -> None:
    reset_bus()
    yield
    reset_bus()


@pytest.mark.asyncio
async def test_start_starts_redis_and_installs_bus_singleton() -> None:
    service = _build_service()
    fake_bus = MagicMock(spec=RedisEventBus)

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=fake_bus,
    ) as redis_bus_cls:
        await service.start()

    service.redis_service.client.connect.assert_awaited_once()
    redis_bus_cls.assert_called_once_with(service.redis_service)
    assert get_bus() is fake_bus
    assert service.bus is fake_bus
    assert service.state == ServiceState.RUNNING


@pytest.mark.asyncio
async def test_start_is_idempotent_when_redis_already_running() -> None:
    service = _build_service()
    await service.redis_service.start()

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=MagicMock(spec=RedisEventBus),
    ):
        await service.start()

    service.redis_service.client.connect.assert_awaited_once()


@pytest.mark.asyncio
async def test_start_raises_when_redis_connect_fails() -> None:
    service = _build_service(connect_ok=False)

    with pytest.raises(RuntimeError, match="Failed to connect to Redis"):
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
    assert service.state == ServiceState.STOPPED
    assert isinstance(get_bus(), EventBus)


@pytest.mark.asyncio
async def test_add_listener_delegates_to_bus() -> None:
    service = _build_service()
    fake_bus = MagicMock(spec=RedisEventBus)
    fake_listener = MagicMock()

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=fake_bus,
    ):
        await service.start()
        fake_bus.add_listener.return_value = fake_listener

        def _handler(_payload: object) -> None:
            return None

        listener = service.add_listener("Test", "some_event", _handler)

    fake_bus.add_listener.assert_called_once_with("Test", "some_event", _handler)
    assert listener is fake_listener


@pytest.mark.asyncio
async def test_remove_listener_delegates_to_bus() -> None:
    service = _build_service()
    fake_bus = MagicMock(spec=RedisEventBus)
    listener = MagicMock()

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=fake_bus,
    ):
        await service.start()
        service.remove_listener(listener)

    fake_bus.remove_listener.assert_called_once_with(listener)


@pytest.mark.asyncio
async def test_publish_delegates_to_bus() -> None:
    service = _build_service()
    fake_bus = MagicMock(spec=RedisEventBus)
    fake_bus.publish = AsyncMock()

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=fake_bus,
    ):
        await service.start()
        await service.publish("telegram_notification", {"data": "x"})

    fake_bus.publish.assert_awaited_once_with(
        "telegram_notification", {"data": "x"}
    )


@pytest.mark.asyncio
async def test_stop_releases_redis_when_last_dependent() -> None:
    service = _build_service()
    fake_bus = MagicMock(spec=RedisEventBus)
    fake_bus.aclose = AsyncMock()

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=fake_bus,
    ):
        await service.start()
        await service.stop()

    service.redis_service.client.disconnect.assert_awaited_once()
    assert service.redis_service.state == ServiceState.STOPPED
