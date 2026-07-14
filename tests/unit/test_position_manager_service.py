"""Unit tests for :class:`PositionManagerService`."""

from unittest.mock import MagicMock

import pytest

from src.services.position_manager_service import (
    PositionManagerConfig,
    PositionManagerService,
)


def _postgres_service() -> MagicMock:
    service = MagicMock()
    service.service_id = "postgres"
    service.pool = MagicMock()
    return service


def _redis_service() -> MagicMock:
    service = MagicMock()
    service.service_id = "redis"
    service.client = MagicMock()
    service.require_client.return_value = service.client
    return service


def test_position_manager_service_declares_postgres_and_redis_dependencies():
    postgres = _postgres_service()
    redis = _redis_service()
    config = PositionManagerConfig()

    pm = PositionManagerService(config, postgres, redis)

    assert pm.service_id == "position_manager"
    assert postgres in pm.dependencies
    assert redis in pm.dependencies
    assert pm.postgres_service is postgres
    assert pm.redis_service is redis
    assert pm.position_crud is not None


@pytest.mark.asyncio
async def test_position_manager_service_on_start_marks_running():
    postgres = _postgres_service()
    redis = _redis_service()
    pm = PositionManagerService(PositionManagerConfig(), postgres, redis)

    await pm.on_start()

    assert pm.is_running
    redis.require_client.assert_called_once()


@pytest.mark.asyncio
async def test_position_manager_service_on_stop_clears_cache():
    postgres = _postgres_service()
    redis = _redis_service()
    pm = PositionManagerService(PositionManagerConfig(), postgres, redis)
    pm._positions_cache["pos-1"] = MagicMock()

    await pm.on_stop()

    assert pm._positions_cache == {}
