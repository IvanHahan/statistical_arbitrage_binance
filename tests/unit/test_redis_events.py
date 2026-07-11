"""Unit tests for :class:`RedisEventBus` publish wiring."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventEnvelope, RedisEventBus


@pytest.mark.asyncio
async def test_publish_writes_envelope_to_stream() -> None:
    redis = MagicMock()
    redis.xadd = AsyncMock(return_value="1-0")
    bus = RedisEventBus(redis)

    await bus.publish("position_opened", {"position_id": "p1"})

    redis.xadd.assert_awaited_once()
    args, kwargs = redis.xadd.await_args
    assert args[0] == "events:position_opened"
    envelope = EventEnvelope.model_validate_json(args[1]["data"])
    assert envelope.event_type == "position_opened"
    assert envelope.payload == {"position_id": "p1"}
    assert kwargs["maxlen"] == 10_000
    assert kwargs["approximate"] is True


@pytest.mark.asyncio
async def test_add_listener_registers_handler() -> None:
    redis = MagicMock()
    redis.xgroup_create = AsyncMock()
    redis.xreadgroup = AsyncMock(return_value=[])
    bus = RedisEventBus(redis)

    seen: list[dict[str, str]] = []

    def handler(payload: dict[str, str]) -> None:
        seen.append(payload)

    listener = bus.add_listener("Trade Manager", "position_opened", handler)

    assert listener.name == "Trade Manager"
    assert bus.subscribers("position_opened") == [handler]

    await bus.aclose()
