"""Telegram notifier — event-bus subscriber that forwards alerts to the bot."""

from __future__ import annotations

import json

from src.domain import Position
from src.services.event_bus import EventType
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.payloads import parse_telegram_notification
from src.services.event_bus.service import RedisEventBusService
from src.services.service import Service
from src.services.telegram_bot_service import TelegramBotService

SERVICE_ID = "telegram_notifier"


class TelegramNotifierService(Service):
    """Subscribe to operator-facing events and send them via Telegram.

    Listening is decoupled from :class:`~src.services.telegram_bot_service.TelegramBotService`:
    this service owns event-bus subscriptions; the bot service owns Pyrogram
    connectivity and ``send_message`` calls.
    """

    def __init__(
        self,
        telegram_bot_service: TelegramBotService,
        event_bus_service: RedisEventBusService,
    ) -> None:
        super().__init__(service_id=SERVICE_ID, name="Telegram Notifier")
        self._telegram_bot = telegram_bot_service
        self._event_bus_service = event_bus_service
        self.depends_on(event_bus_service)
        self.depends_on(telegram_bot_service)
        self._listeners: list[Listener] = []

    async def on_start(self) -> None:
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.EXECUTED_TRADE,
                self._on_executed_trade,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.TELEGRAM_NOTIFICATION,
                self._on_telegram_notification,
            )
        )
        self._mark_running()

    async def on_stop(self) -> None:
        for listener in list(self._listeners):
            self._event_bus_service.remove_listener(listener)
        self._listeners.clear()

    async def _on_executed_trade(self, payload: dict[str, str]) -> None:
        position = Position(**json.loads(payload["data"]))
        await self._telegram_bot.send_position_update(position)

    async def _on_telegram_notification(self, payload: dict[str, str]) -> None:
        notification = parse_telegram_notification(payload)
        await self._telegram_bot.send_notification(notification)


__all__ = ["SERVICE_ID", "TelegramNotifierService"]
