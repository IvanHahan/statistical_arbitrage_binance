"""Telegram bot interface using Pyrogram."""

import json
from typing import Optional

from loguru import logger
from pyrogram import Client, filters
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from src.domain import Position
from src.infra.redis_client import get_redis_client
from src.position_manager import get_position_manager
from src.runner import get_runner
from src.streams.consumer import RedisStreamConsumer
from src.trade_manager import TRADES_STREAM, get_trade_manager
from src.utils.config import TelegramConfig


class TelegramBot:
    """Telegram trading bot with strategy management capabilities."""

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
        self.bot.on_message(filters.command("ping"))(self.handle_ping)
        self.bot.on_message(filters.command("close_all"))(self.handle_close_all)
        self.bot.on_message(filters.command("pause_all_strategies"))(
            self.handle_pause_all
        )
        self.bot.on_message(filters.command("start_strategy"))(
            self.handle_start_strategy
        )
        self.bot.on_message(filters.command("pause_strategy"))(
            self.handle_pause_strategy
        )
        self.bot.on_message(filters.command("start_all_strategies"))(
            self.handle_start_all
        )
        self.bot.on_message(filters.command("start"))(self.handle_start)
        self.bot.on_message(filters.command("stop"))(self.handle_stop)
        self.bot.on_message(filters.command("help"))(self.handle_help)
        self.bot.on_message(filters.command("menu"))(self.handle_menu)
        self.bot.on_message(filters.command("strategies"))(self.handle_list_strategies)
        self.bot.on_message(filters.command("get_chat_id"))(self.get_chat_id)
        self.bot.on_callback_query()(self.handle_callback)
        self.bot.on_message(filters.command("get_positions"))(self.handle_get_positions)

    async def on_position_update(self, position: Position) -> None:
        """Handle position updates from the trades stream."""
        message = self._format_position_message(position)
        await self.bot.send_message(chat_id=self.config.chat_id, text=message)

    @staticmethod
    def _format_position_message(position: Position) -> str:
        """Format a position update as a readable message."""
        status_emoji = "🟢" if position.status.lower() == "open" else "🔴"
        legs_info = "\n".join(
            f"  {leg.symbol}: {leg.side} ({leg.status}), qty={leg.quantity}, entry={leg.entry_price}"
            for leg in position.legs
        )

        return (
            f"{status_emoji} Position Update:\n"
            f"ID: {position.id}\n"
            f"Strategy: {position.strategy_type}\n"
            f"Status: {position.status}\n"
            f"Unrealized {position.total_unrealized_pnl:.2f}\n"
            f"Realized {position.total_realized_pnl:.2f}\n"
            f"Expected {position.total_expected_pnl:.2f}\n"
            f"Entry Time: {position.entry_time}\n"
            f"Reason: {position.metadata.get('reason', 'N/A')}\n"
            f"Legs:\n{legs_info}"
        )

    @staticmethod
    async def handle_ping(client: Client, message: Message) -> None:
        """Handle ping command to check bot responsiveness."""
        await message.reply_text("Pong")

    @staticmethod
    async def get_chat_id(client: Client, message: Message) -> None:
        """Reply with the current chat ID."""
        await message.reply_text(f"Chat ID: {message.chat.id}")

    @staticmethod
    async def handle_close_all(client: Client, message: Message) -> None:
        """Close all active trading positions."""
        active_positions = await get_position_manager().get_all_active_positions()

        if not active_positions:
            await message.reply_text("No active positions to close.")
            return

        await message.reply_text("Closing all positions...")
        await get_trade_manager().close_all_positions()
        await message.reply_text("All positions have been closed.")

    @staticmethod
    async def handle_pause_all(client: Client, message: Message) -> None:
        """Pause all trading strategies."""
        await message.reply_text("Pausing trading...")
        await get_runner().pause_all_strategies()
        await message.reply_text("Trading paused.")

    @staticmethod
    async def handle_start_strategy(client: Client, message: Message) -> None:
        """Start a specific trading strategy."""
        if len(message.command) < 2:
            await message.reply_text("Usage: /start_strategy <strategy_name>")
            return

        strategy_name = message.command[1]
        await message.reply_text(f"Starting strategy '{strategy_name}'...")
        await get_runner().start_strategy(strategy_name)
        await message.reply_text(f"Strategy '{strategy_name}' started.")

    @staticmethod
    async def handle_pause_strategy(client: Client, message: Message) -> None:
        """Pause a specific trading strategy."""
        if len(message.command) < 2:
            await message.reply_text("Usage: /pause_strategy <strategy_name>")
            return

        strategy_name = message.command[1]
        await message.reply_text(f"Pausing strategy '{strategy_name}'...")
        await get_runner().pause_strategy(strategy_name)
        await message.reply_text(f"Strategy '{strategy_name}' paused.")

    @staticmethod
    async def handle_start_all(client: Client, message: Message) -> None:
        """Start all trading strategies."""
        await message.reply_text("Starting trading...")
        await get_runner().start_all_strategies()
        await message.reply_text("Trading started.")

    async def handle_start(self, client: Client, message: Message) -> None:
        """Start the trading bot and all its components."""
        await message.reply_text("Starting bot...")
        await get_runner().start()
        self.consumer.start()
        await message.reply_text(
            "Bot started.", reply_markup=self._get_strategies_keyboard()
        )

    async def handle_stop(self, client: Client, message: Message) -> None:
        """Stop the trading bot and all its components."""
        await message.reply_text("Stopping bot...")
        await get_runner().stop()
        self.consumer.stop()
        await message.reply_text("Bot stopped.")

    @staticmethod
    async def handle_help(client: Client, message: Message) -> None:
        """Display help message with available commands."""
        help_text = (
            "Available commands:\n"
            "/ping - Check if the bot is responsive\n"
            "/close_all - Close all active positions\n"
            "/pause_all_strategies - Pause all trading strategies\n"
            "/start_strategy <strategy_name> - Start a specific trading strategy\n"
            "/pause_strategy <strategy_name> - Pause a specific trading strategy\n"
            "/start_all_strategies - Start all trading strategies\n"
            "/start - Start the trading bot\n"
            "/stop - Stop the trading bot\n"
            "/help - Show this help message\n"
            "/menu - Show a keyboard to start/pause strategies\n"
            "/strategies - List available strategies and status\n"
            "/get_positions - Show all active positions"
        )
        await message.reply_text(help_text)

    @staticmethod
    def _get_strategies_keyboard() -> InlineKeyboardMarkup:
        """Build inline keyboard with Start/Pause buttons for strategies."""
        runner = get_runner()

        if not runner or not getattr(runner, "strategies", None):
            # Add a button for get_positions even if no strategies
            return InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "No strategies available", callback_data="noop"
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            "Show Active Positions", callback_data="get_positions_menu"
                        )
                    ],
                ]
            )

        rows = []
        any_active = False
        any_paused = False

        for name, strat in runner.strategies.items():
            is_active = getattr(strat, "is_listening", False)
            any_active = any_active or is_active
            any_paused = any_paused or (not is_active)

            button_text = f"Pause {name}" if is_active else f"Start {name}"
            callback_data = f"pause:{name}" if is_active else f"start:{name}"
            rows.append(
                [InlineKeyboardButton(button_text, callback_data=callback_data)]
            )

        # Add control row for bulk operations
        control_buttons = []
        if any_paused:
            control_buttons.append(
                InlineKeyboardButton("Start all strategies", callback_data="start_all")
            )
        if any_active:
            control_buttons.append(
                InlineKeyboardButton("Pause all strategies", callback_data="pause_all")
            )

        if control_buttons:
            rows.append(control_buttons)
        # Add a button for get_positions
        rows.append(
            [
                InlineKeyboardButton(
                    "Show Active Positions", callback_data="get_positions_menu"
                )
            ]
        )
        return InlineKeyboardMarkup(rows)

    @staticmethod
    def _get_positions_keyboard(positions: list[Position]) -> InlineKeyboardMarkup:
        """Build inline keyboard with close buttons for each position."""
        rows = []

        for pos in positions:
            # Create a button for each position with close action
            button_text = f"❌ Close {pos.strategy_type} (ID: {pos.id[:8]}...)"
            callback_data = f"close_pos:{pos.id}"
            rows.append(
                [InlineKeyboardButton(button_text, callback_data=callback_data)]
            )

        # Add a "Close All" button at the end
        if positions:
            rows.append(
                [
                    InlineKeyboardButton(
                        "❌ Close All Positions", callback_data="close_all_positions"
                    )
                ]
            )

        # Add a refresh button
        rows.append(
            [InlineKeyboardButton("🔄 Refresh", callback_data="get_positions_menu")]
        )

        return InlineKeyboardMarkup(rows)

    async def handle_menu(self, client: Client, message: Message) -> None:
        """Show inline keyboard for strategy controls."""
        await message.reply_text(
            "Strategy Manager:", reply_markup=self._get_strategies_keyboard()
        )

    @staticmethod
    async def handle_list_strategies(client: Client, message: Message) -> None:
        """List all available strategies with their current status."""
        runner = get_runner()

        if not runner or not getattr(runner, "strategies", None):
            await message.reply_text(
                "No strategies configured or runner not initialized."
            )
            return

        lines = ["Available strategies:"]
        for name, strat in runner.strategies.items():
            status = "Active" if getattr(strat, "is_listening", False) else "Paused"

            # Add strategy-specific details
            extra_info = None
            if hasattr(strat, "pair"):
                extra_info = f"pair={getattr(strat, 'pair')}"
            elif hasattr(strat, "assets"):
                extra_info = f"assets={getattr(strat, 'assets')}"

            line = f"- {name}: {status}"
            if extra_info:
                line += f" ({extra_info})"
            lines.append(line)

        await message.reply_text("\n".join(lines))

    async def handle_callback(
        self, client: Client, callback_query: CallbackQuery
    ) -> None:
        """Handle inline keyboard callback queries for strategy controls."""
        data = (callback_query.data or "").strip()

        if not data:
            await callback_query.answer("No action specified.")
            return

        runner = get_runner()
        if not runner:
            await callback_query.answer("Runner is not initialized.")
            return

        # Route to appropriate handler
        if data.startswith("start:"):
            await self._handle_start_strategy_callback(callback_query, data, runner)
        elif data.startswith("pause:"):
            await self._handle_pause_strategy_callback(callback_query, data, runner)
        elif data == "start_all":
            await self._handle_start_all_callback(callback_query, runner)
        elif data == "pause_all":
            await self._handle_pause_all_callback(callback_query, runner)
        elif data == "noop":
            await callback_query.answer("No strategies available.")
        elif data == "get_positions_menu":
            await self._handle_get_positions_callback(callback_query)
        elif data.startswith("close_pos:"):
            await self._handle_close_position_callback(callback_query, data)
        elif data == "close_all_positions":
            await self._handle_close_all_positions_callback(callback_query)
        else:
            await callback_query.answer("Unknown action")

    async def _handle_close_position_callback(
        self, callback_query: CallbackQuery, data: str
    ) -> None:
        """Handle callback to close a single position."""
        position_id = data.split(":", 1)[1]
        await callback_query.answer(f"Closing position {position_id[:8]}...")

        try:
            # Close the specific position
            await get_trade_manager().close_position(position_id)

            # Refresh the positions display
            positions = await get_position_manager().get_all_active_positions()

            if positions:
                new_text = "\n\n".join(
                    self._format_position_message(pos) for pos in positions
                )
            else:
                new_text = "✅ Position closed. No active positions remaining."

            await callback_query.edit_message_text(
                new_text,
                reply_markup=(
                    self._get_positions_keyboard(positions)
                    if positions
                    else self._get_strategies_keyboard()
                ),
            )
        except Exception as e:
            logger.error(f"Failed to close position '{position_id}': {e}")
            await callback_query.answer(
                f"⚠️ Failed to close position: {e}", show_alert=True
            )

    async def _handle_close_all_positions_callback(
        self, callback_query: CallbackQuery
    ) -> None:
        """Handle callback to close all positions."""
        await callback_query.answer("Closing all positions...")

        try:
            await get_trade_manager().close_all_positions()

            await callback_query.edit_message_text(
                "✅ All positions have been closed.",
                reply_markup=self._get_strategies_keyboard(),
            )
        except Exception as e:
            logger.error(f"Failed to close all positions: {e}")
            await callback_query.answer(
                f"⚠️ Failed to close all positions: {e}", show_alert=True
            )

    async def _handle_get_positions_callback(
        self, callback_query: CallbackQuery
    ) -> None:
        """Show active positions with close buttons for each position."""

        positions = await get_position_manager().get_all_active_positions()

        # Build new text
        if positions:
            new_text = "\n\n".join(
                self._format_position_message(pos) for pos in positions
            )
            keyboard = self._get_positions_keyboard(positions)
        else:
            new_text = "No active positions."
            keyboard = self._get_strategies_keyboard()

        message = callback_query.message
        current_text = message.text if message else None

        # Determine whether the text is unchanged
        unchanged = current_text == new_text

        # Case 1: No positions + unchanged → nothing to update
        if unchanged and not positions:
            await callback_query.answer("No change in positions.")
            return

        # Case 2: Positions exist + unchanged → force update with zero-width space
        if unchanged and positions:
            new_text += "\u200b"

        # Try editing the message safely
        # Answer callback first to avoid timeout, then edit
        await callback_query.answer()
        try:
            await callback_query.edit_message_text(
                new_text,
                reply_markup=keyboard,
            )
        except Exception as e:
            # This handles deleted messages, race conditions, and Telegram internals
            # Note: callback already answered above, so just log the error
            logger.error(f"[PositionsCallback] edit_message_text failed: {e}")

    @staticmethod
    async def handle_get_positions(client: Client, message: Message) -> None:
        """Show all active trading positions."""
        positions = await get_position_manager().get_all_active_positions()
        if not positions:
            await message.reply_text("No active positions.")
            return
        for pos in positions:
            msg = TelegramBot._format_position_message(pos)
            await message.reply_text(msg)

    async def _handle_start_strategy_callback(
        self, callback_query: CallbackQuery, data: str, runner
    ) -> None:
        """Handle callback to start a single strategy."""
        name = data.split(":", 1)[1]
        await callback_query.answer(f"Starting {name}...")

        try:
            await runner.start_strategy(name)
            await callback_query.edit_message_text(
                f"✅ Strategy '{name}' started.",
                reply_markup=self._get_strategies_keyboard(),
            )
        except Exception as e:
            logger.error(f"Failed to start strategy '{name}': {e}")
            await callback_query.edit_message_text(
                f"⚠️ Failed to start '{name}': {e}",
                reply_markup=self._get_strategies_keyboard(),
            )

    async def _handle_pause_strategy_callback(
        self, callback_query: CallbackQuery, data: str, runner
    ) -> None:
        """Handle callback to pause a single strategy."""
        name = data.split(":", 1)[1]
        await callback_query.answer(f"Pausing {name}...")

        try:
            await runner.pause_strategy(name)
            await callback_query.edit_message_text(
                f"🛑 Strategy '{name}' paused.",
                reply_markup=self._get_strategies_keyboard(),
            )
        except Exception as e:
            logger.error(f"Failed to pause strategy '{name}': {e}")
            await callback_query.edit_message_text(
                f"⚠️ Failed to pause '{name}': {e}",
                reply_markup=self._get_strategies_keyboard(),
            )

    async def _handle_start_all_callback(
        self, callback_query: CallbackQuery, runner
    ) -> None:
        """Handle callback to start all strategies."""
        await callback_query.answer("Starting all strategies...")

        try:
            await runner.start_all_strategies()
            await callback_query.edit_message_text(
                "✅ All strategies started.",
                reply_markup=self._get_strategies_keyboard(),
            )
        except Exception as e:
            logger.error(f"Failed to start all strategies: {e}")
            await callback_query.edit_message_text(
                f"⚠️ Failed to start all strategies: {e}",
                reply_markup=self._get_strategies_keyboard(),
            )

    async def _handle_pause_all_callback(
        self, callback_query: CallbackQuery, runner
    ) -> None:
        """Handle callback to pause all strategies."""
        await callback_query.answer("Pausing all strategies...")

        try:
            await runner.pause_all_strategies()
            await callback_query.edit_message_text(
                "🛑 All strategies paused.",
                reply_markup=self._get_strategies_keyboard(),
            )
        except Exception as e:
            logger.error(f"Failed to pause all strategies: {e}")
            await callback_query.edit_message_text(
                f"⚠️ Failed to pause all strategies: {e}",
                reply_markup=self._get_strategies_keyboard(),
            )

    def _setup_consumer(self) -> None:
        """Initialize and configure the Redis stream consumer."""
        self.consumer = RedisStreamConsumer(redis_client=get_redis_client())
        self.consumer.parser = lambda data: Position(**json.loads(data["data"]))
        self.consumer.register_callback(TRADES_STREAM, self.on_position_update)

    async def startup(self) -> None:
        """Initialize bot components and send startup notification."""
        self._setup_consumer()

        if not self.bot.is_connected:
            await self.bot.start()
        self.consumer.start()

    async def stop(self) -> None:
        """Stop the bot and its components."""
        if self.bot.is_connected:
            await self.bot.stop()


# Module-level instance and startup function for backward compatibility
config = TelegramConfig()
trading_bot = TelegramBot(config)
