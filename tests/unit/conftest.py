"""Shared unit-test fixtures."""

from __future__ import annotations

import json

import pytest

from src.services.event_bus import EventBus, EventType, get_bus, reset_bus, set_bus


class CapturingEventBus(EventBus):
    """In-memory bus that records published events."""

    def __init__(self) -> None:
        super().__init__()
        self.published: list[tuple[str, object]] = []

    async def publish(self, event_type: str, payload: object) -> None:
        self.published.append((event_type, payload))
        await super().publish(event_type, payload)


@pytest.fixture(autouse=True)
def capturing_event_bus():
    """Install a capturing in-process bus for producers using ``get_bus()``."""
    reset_bus()
    bus = CapturingEventBus()
    set_bus(bus)
    yield bus
    reset_bus()


def _bus_published_events() -> list[tuple[str, object]]:
    """Return events recorded by :class:`CapturingEventBus`, if installed."""
    bus = get_bus()
    published = getattr(bus, "published", None)
    if not isinstance(published, list):
        return []
    return published


def published_trade_signals() -> list[dict]:
    """Return decoded trade-signal payloads published on the global bus."""
    return [
        json.loads(payload["data"])
        for event_type, payload in _bus_published_events()
        if event_type == EventType.TRADE_SIGNAL
    ]


def published_trading_locks() -> list[dict]:
    """Return trading-lock payloads published on the global bus."""
    return [
        payload
        for event_type, payload in _bus_published_events()
        if event_type == EventType.TRADING_LOCK
    ]


def published_trading_unlocks() -> list[dict]:
    return [
        payload
        for event_type, payload in _bus_published_events()
        if event_type == EventType.TRADING_UNLOCK
    ]
