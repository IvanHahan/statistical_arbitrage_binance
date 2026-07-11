"""Unit tests for :class:`PostgresService`."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.postgres_service import PostgresService
from src.services.service import ServiceStatus


def _build_service() -> PostgresService:
    pool = MagicMock()
    pool.initialize = AsyncMock()
    pool.close = AsyncMock()
    return PostgresService(pool)


@pytest.mark.asyncio
async def test_start_initializes_pool_and_marks_running() -> None:
    service = _build_service()

    await service.start()

    service.pool.initialize.assert_awaited_once()
    assert service.status == ServiceStatus.RUNNING


@pytest.mark.asyncio
async def test_start_is_idempotent_when_already_running() -> None:
    service = _build_service()

    await service.start()
    await service.start()

    service.pool.initialize.assert_awaited_once()


@pytest.mark.asyncio
async def test_stop_closes_pool_and_marks_stopped() -> None:
    service = _build_service()
    await service.start()

    await service.stop()

    service.pool.close.assert_awaited_once()
    assert service.status == ServiceStatus.STOPPED


@pytest.mark.asyncio
async def test_stop_is_idempotent_when_already_stopped() -> None:
    service = _build_service()

    await service.stop()

    service.pool.close.assert_not_awaited()
