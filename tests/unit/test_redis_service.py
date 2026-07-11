"""Unit tests for :class:`RedisService`."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.redis_service import RedisService
from src.services.service import ServiceStatus


def _build_service(*, connect_ok: bool = True) -> RedisService:
    client = MagicMock()
    client.connect = AsyncMock(return_value=connect_ok)
    client.disconnect = AsyncMock()
    return RedisService(client)


@pytest.mark.asyncio
async def test_start_connects_client_and_marks_running() -> None:
    service = _build_service()

    await service.start()

    service.client.connect.assert_awaited_once()
    assert service.status == ServiceStatus.RUNNING


@pytest.mark.asyncio
async def test_start_is_idempotent_when_already_running() -> None:
    service = _build_service()

    await service.start()
    await service.start()

    service.client.connect.assert_awaited_once()


@pytest.mark.asyncio
async def test_start_is_noop_when_already_starting() -> None:
    service = _build_service()
    service._status = ServiceStatus.STARTING  # noqa: SLF001

    await service.start()

    service.client.connect.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_raises_when_connect_returns_false() -> None:
    service = _build_service(connect_ok=False)

    with pytest.raises(RuntimeError, match="Failed to connect to Redis"):
        await service.start()


@pytest.mark.asyncio
async def test_stop_disconnects_client_and_marks_stopped() -> None:
    service = _build_service()
    await service.start()

    await service.stop()

    service.client.disconnect.assert_awaited_once()
    assert service.status == ServiceStatus.STOPPED


@pytest.mark.asyncio
async def test_pool_property_delegates_to_client_pool() -> None:
    service = _build_service()
    fake_pool = object()
    type(service.client).pool = property(lambda self: fake_pool)

    assert service.pool is fake_pool


@pytest.mark.asyncio
async def test_stop_is_idempotent_when_already_stopped() -> None:
    service = _build_service()

    await service.stop()

    service.client.disconnect.assert_not_awaited()
