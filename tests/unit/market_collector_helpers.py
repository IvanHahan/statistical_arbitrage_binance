"""Shared helpers for market collector unit tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from src.services.event_bus.service import RedisEventBusService
from src.services.market_collector_service import (
    MarketCollectorConfig,
    MarketCollectorService,
)
from src.services.postgres_service import PostgresService
from src.services.redis_service import RedisService


def make_market_collector_service(
    *,
    config: MarketCollectorConfig | None = None,
    exchange_ws_client: MagicMock | None = None,
    event_bus_service: RedisEventBusService | None = None,
    postgres_service: PostgresService | None = None,
) -> MarketCollectorService:
    redis_wrapper = MagicMock()
    redis_wrapper.connect = AsyncMock(return_value=True)
    redis_wrapper.is_connected = True
    redis_wrapper.disconnect = AsyncMock()

    if event_bus_service is None:
        event_bus_service = RedisEventBusService(RedisService(redis_wrapper))
        event_bus_service.publish = AsyncMock()

    if postgres_service is None:
        postgres_service = PostgresService(MagicMock())

    return MarketCollectorService(
        config or MarketCollectorConfig(),
        event_bus_service=event_bus_service,
        exchange_ws_client=exchange_ws_client or MagicMock(),
        exchange_client=MagicMock(),
        postgres_service=postgres_service,
    )
