"""Telegram bot interface using Pyrogram."""

import json
from typing import Any, Optional

from pyrogram import Client, filters

from src.domain import Position, TelegramNotification
from src.infra.redis_client import get_redis_client
from src.runner import get_runner
from src.streams.consumer import RedisStreamConsumer
from src.streams.listeners import (
    StreamKey,
    TelegramNotificationListener,
    parse_telegram_notification,
)
from src.trade_manager import TRADES_STREAM
from src.utils.config import TelegramConfig
from src.utils.logging import logger

from .discovery_handlers import handle_discover_pairs, handle_discover_pairs_button
from .handlers import (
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
    handle_status_collector_button,
    handle_status_pairs_button,
    handle_status_risk_button,
    handle_status_scheduler_button,
    handle_status_strategy_button,
    handle_strategies_button,
    handler_per_strategy_stats_button,
    handler_per_symbol_stats_button,
)
from .keyboards import (
    BTN_BACK,
    BTN_CLOSE_ALL,
    BTN_DISCOVER_PAIRS,
    BTN_HELP,
    BTN_MAIN_STATS,
    BTN_PAUSE_ALL,
    BTN_PER_STRATEGY_PNL,
    BTN_PER_SYMBOL_PNL,
    BTN_POSITIONS,
    BTN_START_ALL,
    BTN_STATISTICS,
    BTN_STATUS,
    BTN_STATUS_COLLECTOR,
    BTN_STATUS_PAIRS,
    BTN_STATUS_RISK,
    BTN_STATUS_SCHEDULER,
    BTN_STATUS_STRATEGY,
    BTN_STRATEGIES,
    get_main_keyboard,
)
from .utils import split_message


class TelegramBot(TelegramNotificationListener):
    """Telegram trading bot with strategy management capabilities.

    The bot is the sole consumer of the ``telegram:notify`` stream
    (ADR-007): ``_setup_consumer`` registers a second callback on
    that stream, and ``on_telegram_notification`` is the only place
    in ``src/`` that calls ``self.bot.send_message(...)`` for
    outbound operator alerts. Transport failures are swallowed here
    so a Telegram outage cannot break the trade loop.
    """

    def __init__(self, config: TelegramConfig):
        self.config = config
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
        # Command handlers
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
        self.bot.on_message(filters.command("discover_pairs"))(handle_discover_pairs)

        # Callback query handler
        self.bot.on_callback_query()(handle_callback)

        # Persistent keyboard button handlers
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
        self.bot.on_message(filters.regex(f"^{BTN_DISCOVER_PAIRS}$"))(
            handle_discover_pairs_button
        )

        # Status submenu button handlers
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
        self.bot.on_message(filters.regex(f"^{BTN_STATUS_PAIRS}$"))(
            handle_status_pairs_button
        )

    async def on_position_update(self, position: Position) -> None:
        """Handle position updates from the trades stream."""
        for chunk in split_message(format_position_message(position)):
            await self.bot.send_message(chat_id=self.config.chat_id, text=chunk)

    async def on_telegram_notification(
        self, notification: TelegramNotification
    ) -> None:
        """Handle an outbound operator alert from the ``telegram:notify`` stream.

        The bot is the single consumer; producers (TradeManager,
        PairDiscoveryJob, PositionReconcilerJob) publish via
        ``src.utils.alerts.publish_alert`` and never call the bot
        directly. Transport failures (network down, rate-limited,
        etc.) are logged at DEBUG and swallowed so a Telegram outage
        does not propagate into the trade loop — the alert is already
        in the stream for replay.
        """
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
        from .handlers import _dry_run_badge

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
            lambda data: self.on_position_update(data),
            parser=lambda data: Position(**json.loads(data["data"])),
        )
        self.consumer.register_callback(
            StreamKey.TELEGRAM_NOTIFY,
            lambda data: self.on_telegram_notification(data),
            parser=parse_telegram_notification,
        )

    async def startup(self) -> None:
        """Initialize bot components and send startup notification."""
        self._setup_consumer()

        if not self.bot.is_connected:
            await self.bot.start()
        if self.consumer is not None:
            self.consumer.start()

    async def stop(self) -> None:
        """Stop the bot and its components."""
        if self.bot.is_connected:
            await self.bot.stop()


# Module-level instance and startup function for backward compatibility.
# ``trading_bot`` is constructed lazily on first attribute access (PEP 562)
# so that importing this module does not require real Telegram credentials
# in the env. Tests that exercise ``TelegramBot`` directly build their own
# instances via ``_build_bot`` in test_telegram_bot_consumer.py.
config = TelegramConfig()
_trading_bot_instance: Optional["TelegramBot"] = None


def __getattr__(name: str) -> Any:
    """PEP 562 module-level lazy attribute access.

    Constructs the ``TelegramBot`` on first access of ``trading_bot`` so
    that ``from src.telegram_bot.bot import trading_bot`` does not
    instantiate a real ``pyrogram.Client`` at import time (which would
    fail loudly when the env vars carry the placeholder values from
    ``.env.template``). The instance is cached for the lifetime of the
    process.
    """
    global _trading_bot_instance
    if name == "trading_bot":
        if _trading_bot_instance is None:
            _trading_bot_instance = TelegramBot(config)
        return _trading_bot_instance
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
