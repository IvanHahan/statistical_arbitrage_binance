"""Unit tests for :class:`RedisEventBus` publish / consume wiring."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.models.event_envelope import EventEnvelope
from src.services.event_bus import RedisEventBus
from src.services.event_bus.in_memory import EventType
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


def _stream_entry(event_type: str, payload: dict, message_id: str) -> tuple[str, dict]:
    envelope = EventEnvelope(
        event_id=message_id,
        event_type=event_type,
        emitted_at=datetime.now(UTC),
        payload=payload,
    )
    return message_id, {"data": envelope.model_dump_json()}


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


@pytest.mark.asyncio
async def test_trade_on_demand_dispatches_every_queued_message() -> None:
    redis_service = _mock_redis_service()
    batch = [
        _stream_entry(EventType.TRADE_ON_DEMAND, {"id": "p1"}, "1-0"),
        _stream_entry(EventType.TRADE_ON_DEMAND, {"id": "p2"}, "2-0"),
        _stream_entry(EventType.TRADE_ON_DEMAND, {"id": "p3"}, "3-0"),
    ]
    redis_service.client.xreadgroup = AsyncMock(
        side_effect=[
            [("events:trade_on_demand", batch)],
            asyncio.CancelledError(),
        ]
    )
    bus = RedisEventBus(redis_service)
    seen: list[str] = []

    async def handler(payload: dict) -> None:
        seen.append(payload["id"])

    bus.add_listener("Trading Service", EventType.TRADE_ON_DEMAND, handler)
    await asyncio.sleep(0.05)
    await bus.aclose()

    assert seen == ["p1", "p2", "p3"]
    assert bus.discarded_while_busy == 0


@pytest.mark.asyncio
async def test_other_streams_keep_only_newest_queued_message() -> None:
    redis_service = _mock_redis_service()
    batch = [
        _stream_entry(EventType.MARKET_TICK, {"symbol": "A"}, "1-0"),
        _stream_entry(EventType.MARKET_TICK, {"symbol": "B"}, "2-0"),
        _stream_entry(EventType.MARKET_TICK, {"symbol": "C"}, "3-0"),
    ]
    redis_service.client.xreadgroup = AsyncMock(
        side_effect=[
            [("events:market_tick", batch)],
            asyncio.CancelledError(),
        ]
    )
    bus = RedisEventBus(redis_service)
    seen: list[str] = []

    async def handler(payload: dict) -> None:
        seen.append(payload["symbol"])

    bus.add_listener("Basket", EventType.MARKET_TICK, handler)
    await asyncio.sleep(0.05)
    await bus.aclose()

    assert seen == ["C"]
    assert bus.discarded_while_busy == 2
    assert redis_service.client.xack.await_count >= 3
