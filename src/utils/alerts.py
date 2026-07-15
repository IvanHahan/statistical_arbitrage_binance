"""Outbound operator-notification helpers.

The project ships a single helper, :func:`publish_alert`, that
publishes a :class:`TelegramNotification` on the event bus.
:class:`~src.services.telegram_notifier_service.TelegramNotifierService`
subscribes and forwards alerts to the Telegram bot.
"""

from typing import Literal

from src.domain import TelegramNotification
from src.services.event_bus import EventType, get_bus


async def publish_alert(
    text: str,
    level: Literal["info", "warning", "error"] = "info",
) -> None:
    """Publish an operator-facing alert on the event bus.

    The payload is a JSON-encoded :class:`TelegramNotification` under
    the standard ``data`` key. The Telegram notifier consumes the event
    and sends the text via ``bot.send_message``; transport failures
    are swallowed at the consumer (not here).
    """
    await get_bus().publish(
        EventType.TELEGRAM_NOTIFICATION,
        {"data": TelegramNotification(text=text, level=level).model_dump_json()},
    )
