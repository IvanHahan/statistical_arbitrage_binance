"""Event bus: in-memory and Redis Streams backends."""

from src.models.event_envelope import EventEnvelope
from src.services.event_bus.in_memory import (
    EventBus,
    EventBusProtocol,
    EventHandler,
    EventType,
    Listener,
    get_bus,
    reset_bus,
    set_bus,
)
from src.services.event_bus.redis_backend import RedisEventBus
from src.services.event_bus.service import SERVICE_ID, RedisEventBusService

__all__ = [
    "SERVICE_ID",
    "EventBus",
    "EventBusProtocol",
    "EventEnvelope",
    "EventHandler",
    "EventType",
    "Listener",
    "RedisEventBus",
    "RedisEventBusService",
    "get_bus",
    "reset_bus",
    "set_bus",
]
