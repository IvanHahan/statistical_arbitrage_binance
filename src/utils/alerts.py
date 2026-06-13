"""Outbound operator-notification helpers.

The project ships a single helper, :func:`publish_alert`, that
publishes a :class:`TelegramNotification` onto the ``telegram:notify``
Redis Stream. The Telegram bot is the sole consumer; the three
producers (TradeManager, PairDiscoveryJob, PositionReconcilerJob)
use this helper instead of reaching back into ``telegram_bot.bot``
directly. See ADR-007 for the binding design.
"""

from typing import Literal

from src.domain import TelegramNotification
from src.streams.listeners import StreamKey
from src.streams.publisher import BasePublisher


async def publish_alert(
    publisher: BasePublisher,
    text: str,
    level: Literal["info", "warning", "error"] = "info",
) -> None:
    """Publish an operator-facing alert on the ``telegram:notify`` stream.

    The payload is a JSON-encoded :class:`TelegramNotification` under
    the standard ``data`` key. The Telegram bot consumes the stream
    and sends the text via ``bot.send_message``; transport failures
    are swallowed at the consumer (not here). The producer's contract
    is that the publish either succeeds (the alert is in the stream
    for replay) or the bus is down.
    """
    await publisher.publish(
        StreamKey.TELEGRAM_NOTIFY,
        {"data": TelegramNotification(text=text, level=level).model_dump_json()},
    )
