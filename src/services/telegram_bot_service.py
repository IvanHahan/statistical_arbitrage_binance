"""Telegram operator bot as a long-lived :class:`Service`."""

from __future__ import annotations

import asyncio
import json
from typing import Optional

from pyrogram import Client, filters
from pyrogram.types import Message

from src.domain import Position, TelegramNotification
from src.infra.redis_client import get_redis_client
from src.runner import get_runner
from src.services.redis_service import RedisService
from src.services.service import Service
from src.streams.consumer import RedisStreamConsumer
from src.streams.listeners import (
    StreamKey,
    TelegramNotificationListener,
    parse_telegram_notification,
)
from src.telegram_bot.handlers import (
    _is_dry_run_active,
    format_position_message,
    get_chat_id,
    handle_back_button,
    handle_callback,
    handle_close_all,
    handle_close_all_button,
    handle_get_positions,
    handle_help,
    handle_help_button,
    handle_list_strategies,
    handle_main_stats_button,
    handle_menu,
    handle_open,
    handle_pause_all,
    handle_pause_all_button,
    handle_pause_level,
    handle_pause_strategy,
    handle_ping,
    handle_positions_button,
    handle_start_all,
    handle_start_all_button,
    handle_start_strategy,
    handle_statistics_button,
    handle_status_button,
    handle_status_baskets_button,
    handle_status_collector_button,
    handle_status_risk_button,
    handle_status_scheduler_button,
    handle_status_strategy_button,
    handle_strategies_button,
    handler_per_strategy_stats_button,
    handler_per_symbol_stats_button,
)
from src.telegram_bot.keyboards import (
    BTN_BACK,
    BTN_CLOSE_ALL,
    BTN_HELP,
    BTN_MAIN_STATS,
    BTN_PAUSE_ALL,
    BTN_PER_STRATEGY_PNL,
    BTN_PER_SYMBOL_PNL,
    BTN_POSITIONS,
    BTN_START_ALL,
    BTN_STATISTICS,
    BTN_STATUS,
    BTN_STATUS_BASKETS,
    BTN_STATUS_COLLECTOR,
    BTN_STATUS_RISK,
    BTN_STATUS_SCHEDULER,
    BTN_STATUS_STRATEGY,
    BTN_STRATEGIES,
    get_main_keyboard,
)
from src.telegram_bot.utils import split_message
from src.trade_manager import TRADES_STREAM
from src.utils.config import TelegramConfig
from src.utils.logging import logger

SERVICE_ID = "telegram_bot"


class TelegramBotService(Service, TelegramNotificationListener):
    """Telegram trading bot with strategy management capabilities.

    The bot is the sole consumer of the ``telegram:notify`` stream
    (ADR-007): ``_setup_consumer`` registers a second callback on
    that stream, and ``on_telegram_notification`` is the only place
    in ``src/`` that calls ``self.bot.send_message(...)`` for
    outbound operator alerts. Transport failures are swallowed here
    so a Telegram outage cannot break the trade loop.
    """

    def __init__(
        self,
        config: TelegramConfig,
        *,
        redis_service: RedisService | None = None,
    ) -> None:
        super().__init__(service_id=SERVICE_ID, name="Telegram Bot")
        self.config = config
        if redis_service is not None:
            self.depends_on(redis_service)
        self.bot = Client(
            "trading_bot",
            api_id=config.api_id,
            api_hash=config.api_hash,
            bot_token=config.bot_token,
        )
        self.consumer: Optional[RedisStreamConsumer] = None
        self._register_handlers()

    def _register_handlers(self) -> None:
        """Register all bot command and callback handlers."""
        self.bot.on_message(filters.command("ping"))(handle_ping)
        self.bot.on_message(filters.command("open"))(handle_open)
        self.bot.on_message(filters.command("close_all"))(handle_close_all)
        self.bot.on_message(filters.command("pause_all_strategies"))(handle_pause_all)
        self.bot.on_message(filters.command("start_strategy"))(handle_start_strategy)
        self.bot.on_message(filters.command("pause_strategy"))(handle_pause_strategy)
        self.bot.on_message(filters.command("pause_level"))(handle_pause_level)
        self.bot.on_message(filters.command("start_all_strategies"))(handle_start_all)
        self.bot.on_message(filters.command("start"))(self._handle_start)
        self.bot.on_message(filters.command("stop"))(self._handle_stop)
        self.bot.on_message(filters.command("help"))(handle_help)
        self.bot.on_message(filters.command("menu"))(handle_menu)
        self.bot.on_message(filters.command("strategies"))(handle_list_strategies)
        self.bot.on_message(filters.command("get_chat_id"))(get_chat_id)
        self.bot.on_message(filters.command("get_positions"))(handle_get_positions)
        self.bot.on_callback_query()(handle_callback)

        self.bot.on_message(filters.regex(f"^{BTN_POSITIONS}$"))(
            handle_positions_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_STRATEGIES}$"))(
            handle_strategies_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_START_ALL}$"))(
            handle_start_all_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_PAUSE_ALL}$"))(
            handle_pause_all_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_CLOSE_ALL}$"))(
            handle_close_all_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_HELP}$"))(handle_help_button)
        self.bot.on_message(filters.regex(f"^{BTN_STATISTICS}$"))(
            handle_statistics_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_BACK}$"))(handle_back_button)
        self.bot.on_message(filters.regex(f"^{BTN_MAIN_STATS}$"))(
            handle_main_stats_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_PER_STRATEGY_PNL}$"))(
            handler_per_strategy_stats_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_PER_SYMBOL_PNL}$"))(
            handler_per_symbol_stats_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_STATUS}$"))(handle_status_button)
        self.bot.on_message(filters.regex(f"^{BTN_STATUS_COLLECTOR}$"))(
            handle_status_collector_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_STATUS_STRATEGY}$"))(
            handle_status_strategy_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_STATUS_RISK}$"))(
            handle_status_risk_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_STATUS_SCHEDULER}$"))(
            handle_status_scheduler_button
        )
        self.bot.on_message(filters.regex(f"^{BTN_STATUS_BASKETS}$"))(
            handle_status_baskets_button
        )

    async def on_position_update(self, position: Position) -> None:
        """Handle position updates from the trades stream."""
        for chunk in split_message(format_position_message(position)):
            await self.bot.send_message(chat_id=self.config.chat_id, text=chunk)

    async def on_telegram_notification(
        self, notification: TelegramNotification
    ) -> None:
        """Handle an outbound operator alert from the ``telegram:notify`` stream."""
        try:
            for chunk in split_message(notification.text):
                await self.bot.send_message(chat_id=self.config.chat_id, text=chunk)
        except Exception:  # noqa: BLE001
            logger.debug("Failed to send Telegram notification")

    async def _handle_start(self, client: Client, message: Message) -> None:
        """Start the trading bot and all its components."""
        await message.reply_text("Starting bot...")
        runner = get_runner()
        if runner is not None:
            await runner.start()
        if self.consumer is not None:
            self.consumer.start()
        from src.telegram_bot.handlers import _dry_run_badge

        await message.reply_text(
            f"{_dry_run_badge()}Bot started.",
            reply_markup=get_main_keyboard(dry_run=_is_dry_run_active()),
        )

    async def _handle_stop(self, client: Client, message: Message) -> None:
        """Stop the trading bot and all its components."""
        await message.reply_text("Stopping bot...")
        runner = get_runner()
        if runner is not None:
            await runner.stop()
        if self.consumer is not None:
            self.consumer.stop()
        await message.reply_text("Bot stopped.")

    def _setup_consumer(self) -> None:
        """Initialize and configure the Redis stream consumer."""
        redis_client = get_redis_client()
        if redis_client is None:
            logger.error("Redis client not available for stream consumer")
            return
        self.consumer = RedisStreamConsumer(redis_client=redis_client)
        self.consumer.register_callback(
            TRADES_STREAM,
            self.on_position_update,
            parser=lambda data: Position(**json.loads(data["data"])),
        )
        self.consumer.register_callback(
            StreamKey.TELEGRAM_NOTIFY,
            self.on_telegram_notification,
            parser=parse_telegram_notification,
        )

    async def on_start(self) -> None:
        await self._start_background_task(self._serve())

    async def _serve(self) -> None:
        """Connect Pyrogram, start the stream consumer, and stay alive."""
        if not self.bot.is_connected:
            await self.bot.start()
        self._mark_running()
        while get_redis_client() is None:
            await asyncio.sleep(0.2)
        self._setup_consumer()
        if self.consumer is not None:
            self.consumer.start()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise

    async def on_stop(self) -> None:
        """Stop the stream consumer and Pyrogram client."""
        if self.consumer is not None:
            self.consumer.stop()
        await self._stop_background_task()
        if self.bot.is_connected:
            await self.bot.stop()


__all__ = ["SERVICE_ID", "TelegramBotService", "TRADES_STREAM"]
