"""Shared helpers for market collector unit tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from src.services.event_bus.service import RedisEventBusService
from src.services.market_collector_controller_service import (
    MarketCollectorControllerService,
)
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
) -> MarketCollectorService:
    redis_wrapper = MagicMock()
    redis_wrapper.connect = AsyncMock(return_value=True)
    redis_wrapper.is_connected = True
    redis_wrapper.disconnect = AsyncMock()

    if event_bus_service is None:
        event_bus_service = RedisEventBusService(RedisService(redis_wrapper))
        event_bus_service.publish = AsyncMock()

    return MarketCollectorService(
        config or MarketCollectorConfig(),
        event_bus_service=event_bus_service,
        exchange_ws_client=exchange_ws_client or MagicMock(),
        exchange_client=MagicMock(),
    )


def make_market_collector_controller(
    *,
    config: MarketCollectorConfig | None = None,
    collector: MarketCollectorService | None = None,
    exchange_ws_client: MagicMock | None = None,
    event_bus_service: RedisEventBusService | None = None,
) -> MarketCollectorControllerService:
    service = collector or make_market_collector_service(
        config=config,
        exchange_ws_client=exchange_ws_client,
        event_bus_service=event_bus_service,
    )
    return MarketCollectorControllerService(
        config or MarketCollectorConfig(),
        market_collector_service=service,
        postgres_service=PostgresService(MagicMock()),
    )
