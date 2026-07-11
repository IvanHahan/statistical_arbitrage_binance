"""Unit tests for ``src.utils.alerts.publish_alert``.

Asserts the published payload shape (event type, ``data`` key, JSON
body, level pass-through, text pass-through, default level).
"""

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from src.domain import TelegramNotification
from src.services.event_bus import EventBus, EventType, get_bus, reset_bus, set_bus


@pytest.fixture(autouse=True)
def _reset_bus_singleton() -> None:
    reset_bus()
    yield
    reset_bus()


class MockBus(EventBus):
    """Captures ``publish`` calls for assertion."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        self.calls.append((event_type, payload))


@pytest.mark.asyncio
async def test_publish_alert_default_level_is_info() -> None:
    bus = MockBus()
    set_bus(bus)
    from src.utils.alerts import publish_alert

    await publish_alert("hello")

    assert len(bus.calls) == 1
    event_type, data = bus.calls[0]
    assert event_type == EventType.TELEGRAM_NOTIFICATION
    assert list(data.keys()) == ["data"]
    payload = TelegramNotification(**json.loads(data["data"]))
    assert payload.text == "hello"
    assert payload.level == "info"


@pytest.mark.asyncio
@pytest.mark.parametrize("level", ["info", "warning", "error"])
async def test_publish_alert_preserves_explicit_level(level: str) -> None:
    bus = MockBus()
    set_bus(bus)
    from src.utils.alerts import publish_alert

    await publish_alert("msg", level=level)

    assert len(bus.calls) == 1
    _event_type, data = bus.calls[0]
    payload = TelegramNotification(**json.loads(data["data"]))
    assert payload.text == "msg"
    assert payload.level == level


@pytest.mark.asyncio
async def test_publish_alert_uses_telegram_notification_event_type() -> None:
    bus = MockBus()
    set_bus(bus)
    from src.utils.alerts import publish_alert

    await publish_alert("x")

    event_type, _ = bus.calls[0]
    assert event_type == EventType.TELEGRAM_NOTIFICATION


@pytest.mark.asyncio
async def test_publish_alert_payload_round_trips_through_telegram_notification() -> (
    None
):
    """The JSON in ``data`` is a faithful ``TelegramNotification``."""
    bus = MockBus()
    set_bus(bus)
    from src.utils.alerts import publish_alert

    await publish_alert("round-trip", level="error")

    _event_type, data = bus.calls[0]
    assert isinstance(data["data"], str)
    notification = TelegramNotification(**json.loads(data["data"]))
    assert notification == TelegramNotification(text="round-trip", level="error")


@pytest.mark.asyncio
async def test_publish_alert_propagates_bus_exceptions() -> None:
    """If the bus is down, the exception propagates to the caller."""

    class FailingBus(EventBus):
        async def publish(self, event_type: str, payload: Any) -> None:
            raise ConnectionError("bus down")

    set_bus(FailingBus())
    from src.utils.alerts import publish_alert

    with pytest.raises(ConnectionError):
        await publish_alert("x")
