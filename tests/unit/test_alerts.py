"""Unit tests for ``src.utils.alerts.publish_alert``.

Asserts the published payload shape (stream key, ``data`` key, JSON
body, level pass-through, text pass-through, default level).
"""

import json
from typing import Any, Dict, Optional

import pytest

from src.domain import TelegramNotification
from src.streams.listeners import StreamKey
from src.utils.alerts import publish_alert


class MockPublisher:
    """Captures ``publish`` calls for assertion.

    Mirrors the ``BasePublisher`` interface used by the project
    (e.g. ``RedisPublisher.publish``); the call signature is what
    the bot's consumer sees on the wire.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, Dict[str, Any]]] = []

    async def publish(
        self, stream: str, data: Dict[str, Any]
    ) -> Optional[str]:
        self.calls.append((stream, data))
        return f"{len(self.calls) - 1}-0"


@pytest.mark.asyncio
async def test_publish_alert_default_level_is_info() -> None:
    publisher = MockPublisher()
    await publish_alert(publisher, "hello")

    assert len(publisher.calls) == 1
    stream, data = publisher.calls[0]
    assert stream == StreamKey.TELEGRAM_NOTIFY
    assert list(data.keys()) == ["data"]
    payload = TelegramNotification(**json.loads(data["data"]))
    assert payload.text == "hello"
    assert payload.level == "info"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "level", ["info", "warning", "error"]
)
async def test_publish_alert_preserves_explicit_level(level: str) -> None:
    publisher = MockPublisher()
    await publish_alert(publisher, "msg", level=level)

    assert len(publisher.calls) == 1
    _stream, data = publisher.calls[0]
    payload = TelegramNotification(**json.loads(data["data"]))
    assert payload.text == "msg"
    assert payload.level == level


@pytest.mark.asyncio
async def test_publish_alert_uses_telegram_notify_stream_key() -> None:
    publisher = MockPublisher()
    await publish_alert(publisher, "x")

    stream, _ = publisher.calls[0]
    assert stream == "telegram:notify"


@pytest.mark.asyncio
async def test_publish_alert_payload_round_trips_through_telegram_notification() -> (
    None
):
    """The JSON in ``data`` is a faithful ``TelegramNotification``."""
    publisher = MockPublisher()
    await publish_alert(publisher, "round-trip", level="error")

    _stream, data = publisher.calls[0]
    assert isinstance(data["data"], str)
    notification = TelegramNotification(**json.loads(data["data"]))
    assert notification == TelegramNotification(
        text="round-trip", level="error"
    )


@pytest.mark.asyncio
async def test_publish_alert_propagates_publisher_exceptions() -> None:
    """If the bus is down, the exception propagates to the caller.

    The producer's contract is "the publish always succeeds or the
    bus is down" — there is no silent swallow here. Callers that
    want best-effort semantics wrap the call in their own
    try/except. The reconciler does this for the cooldown credit
    (T-018 binding decision).
    """

    class FailingPublisher:
        async def publish(
            self, stream: str, data: Dict[str, Any]
        ) -> Optional[str]:
            raise ConnectionError("bus down")

    with pytest.raises(ConnectionError):
        await publish_alert(FailingPublisher(), "x")
