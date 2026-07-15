"""Shared helpers for :class:`TradingService` unit/integration tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from src.services.event_bus.in_memory import EventBus, Listener
from src.services.event_bus.service import RedisEventBusService


def make_mock_event_bus_service() -> MagicMock:
    """Return a minimal mock :class:`RedisEventBusService`."""
    service = MagicMock(spec=RedisEventBusService)
    service._dependencies = set()
    service._dependents = set()
    service.start = AsyncMock()
    service.stop = AsyncMock()
    service._release_dependent = AsyncMock()
    service.publish = AsyncMock()
    service.add_listener = MagicMock(
        side_effect=lambda name, event_type, handler: Listener(
            name=name,
            event_type=event_type,
            handler=handler,
        )
    )
    service.remove_listener = MagicMock()
    return service


def wire_event_bus_service(bus: EventBus) -> MagicMock:
    """Attach an in-memory :class:`EventBus` to a mock service wrapper."""
    service = make_mock_event_bus_service()
    service.publish = bus.publish  # type: ignore[method-assign]

    def add_listener(name: str, event_type: str, handler: object) -> Listener:
        bus.on(event_type, handler)  # type: ignore[arg-type]
        return Listener(name=name, event_type=event_type, handler=handler)

    def remove_listener(listener: Listener) -> None:
        bus.off(listener.event_type, listener.handler)

    service.add_listener = add_listener  # type: ignore[method-assign]
    service.remove_listener = remove_listener  # type: ignore[method-assign]
    return service
