"""Unit tests for :class:`RedisClient` connection pool wiring."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.infra.redis_client import RedisClient, RedisConfig


def _build_client() -> RedisClient:
    return RedisClient(
        RedisConfig(
            host="localhost",
            port=6379,
            db=0,
            max_pool_size=12,
            pool_timeout=7.5,
        )
    )


@pytest.mark.asyncio
async def test_connect_builds_blocking_pool_with_configured_limits() -> None:
    client = _build_client()
    fake_pool = MagicMock()
    fake_redis = AsyncMock()
    fake_redis.ping = AsyncMock(return_value=True)

    with patch(
        "src.infra.redis_client.redis.BlockingConnectionPool.from_url",
        return_value=fake_pool,
    ) as from_url, patch(
        "src.infra.redis_client.redis.Redis",
        return_value=fake_redis,
    ) as redis_cls:
        ok = await client.connect()

    assert ok is True
    from_url.assert_called_once()
    assert from_url.call_args.kwargs["max_connections"] == 12
    assert from_url.call_args.kwargs["timeout"] == 7.5
    redis_cls.assert_called_once_with(connection_pool=fake_pool)
    assert client.pool is fake_pool
    assert client.is_connected is True


@pytest.mark.asyncio
async def test_connect_uses_default_pool_timeout() -> None:
    client = RedisClient(
        RedisConfig(host="localhost", port=6379, db=0, max_pool_size=12)
    )
    fake_pool = MagicMock()
    fake_redis = AsyncMock()
    fake_redis.ping = AsyncMock(return_value=True)

    with patch(
        "src.infra.redis_client.redis.BlockingConnectionPool.from_url",
        return_value=fake_pool,
    ) as from_url, patch(
        "src.infra.redis_client.redis.Redis",
        return_value=fake_redis,
    ):
        ok = await client.connect()

    assert ok is True
    assert from_url.call_args.kwargs["timeout"] == 20.0


@pytest.mark.asyncio
async def test_disconnect_closes_client_and_drains_pool() -> None:
    client = _build_client()
    fake_pool = MagicMock()
    fake_pool.disconnect = AsyncMock()
    fake_redis = AsyncMock()
    fake_redis.ping = AsyncMock(return_value=True)
    fake_redis.aclose = AsyncMock()

    with patch(
        "src.infra.redis_client.redis.BlockingConnectionPool.from_url",
        return_value=fake_pool,
    ), patch(
        "src.infra.redis_client.redis.Redis",
        return_value=fake_redis,
    ):
        await client.connect()

    await client.disconnect()

    fake_redis.aclose.assert_awaited_once()
    fake_pool.disconnect.assert_awaited_once()
    assert client.client is None
    assert client.is_connected is False
    with pytest.raises(RuntimeError, match="not initialized"):
        _ = client.pool


@pytest.mark.asyncio
async def test_connect_failure_tears_down_partial_pool() -> None:
    client = _build_client()
    fake_pool = MagicMock()
    fake_pool.disconnect = AsyncMock()
    fake_redis = AsyncMock()
    fake_redis.ping = AsyncMock(side_effect=RuntimeError("redis down"))
    fake_redis.aclose = AsyncMock()

    with patch(
        "src.infra.redis_client.redis.BlockingConnectionPool.from_url",
        return_value=fake_pool,
    ), patch(
        "src.infra.redis_client.redis.Redis",
        return_value=fake_redis,
    ):
        ok = await client.connect()

    assert ok is False
    fake_pool.disconnect.assert_awaited_once()
    assert client.is_connected is False
