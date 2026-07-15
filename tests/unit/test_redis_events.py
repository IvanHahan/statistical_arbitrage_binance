"""Unit tests for :class:`RedisEventBus` publish wiring."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventEnvelope, RedisEventBus
from src.services.redis_service import RedisService
from src.services.service import ServiceState


def _mock_redis_service() -> RedisService:
    wrapper = MagicMock()
    wrapper.xadd = AsyncMock(return_value="1-0")
    wrapper.xgroup_create = AsyncMock()
    wrapper.xreadgroup = AsyncMock(return_value=[])
    wrapper.xack = AsyncMock()
    wrapper.is_connected = True

    redis_service = RedisService(wrapper)
    redis_service._state = ServiceState.RUNNING  # noqa: SLF001
    return redis_service


@pytest.mark.asyncio
async def test_publish_writes_envelope_to_stream() -> None:
    redis_service = _mock_redis_service()
    bus = RedisEventBus(redis_service)

    await bus.publish("position_opened", {"position_id": "p1"})

    wrapper = redis_service.client
    wrapper.xadd.assert_awaited_once()
    call = wrapper.xadd.await_args
    assert call is not None
    assert call.args[0] == "events:position_opened"
    assert call.kwargs["max_len"] == 10_000
    envelope = EventEnvelope.model_validate_json(call.args[1]["data"])
    assert envelope.event_type == "position_opened"
    assert envelope.payload == {"position_id": "p1"}


@pytest.mark.asyncio
async def test_publish_counts_failure_when_xadd_returns_none() -> None:
    redis_service = _mock_redis_service()
    redis_service.client.xadd = AsyncMock(return_value=None)
    bus = RedisEventBus(redis_service)

    await bus.publish("market_tick", {"symbol": "BTCUSDT"})

    assert bus.failed_emits == 1


@pytest.mark.asyncio
async def test_add_listener_registers_handler() -> None:
    redis_service = _mock_redis_service()
    bus = RedisEventBus(redis_service)

    def handler(payload: dict[str, str]) -> None:
        return None

    listener = bus.add_listener("Trade Manager", "position_opened", handler)

    assert listener.name == "Trade Manager"
    assert bus.subscribers("position_opened") == [handler]

    await bus.aclose()
