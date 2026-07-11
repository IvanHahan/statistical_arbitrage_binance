"""Long-lived process services managed by :class:`ServiceRegistry`."""

from src.services.postgres_service import PostgresService
from src.services.redis_service import RedisService
from src.services.registry import ServiceRegistry
from src.services.service import Service, ServiceSnapshot, ServiceState, make_service_state

__all__ = [
    "PostgresService",
    "RedisService",
    "Service",
    "ServiceRegistry",
    "ServiceSnapshot",
    "ServiceState",
    "make_service_state",
]


def __getattr__(name: str) -> object:
    if name == "TelegramBotService":
        from src.services.telegram_bot_service import TelegramBotService

        return TelegramBotService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
