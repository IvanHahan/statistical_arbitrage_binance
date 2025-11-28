"""Telegram bot interface using Pyrogram."""

import json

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

config = TelegramConfig()

bot = Client(
    "trading_bot",
    api_id=config.api_id,
    api_hash=config.api_hash,
    bot_token=config.bot_token,
)
consumer: RedisStreamConsumer = None


async def on_position(position: Position) -> None:
    """Handle position updates from the trades stream."""
    status_emoji = "🟢" if position.status.lower() == "open" else "🔴"
    message = (
        f"{status_emoji} Position Update:\n"
        f"ID: {position.id}\n"
        f"Strategy: {position.strategy_type}\n"
        f"Status: {position.status}\n"
        f"P&L: Realized {position.total_realized_pnl:.2f}, Unrealized {position.total_unrealized_pnl:.2f}\n"
        f"Entry Time: {position.entry_time}\n"
        f"Close Time: {position.close_time or 'N/A'}\n"
        f"Reason: {position.metadata['reason'] or 'N/A'}\n"
        f"Legs:\n"
        + "\n".join(
            [f"  {leg.symbol}: {leg.side} ({leg.status})" for leg in position.legs]
        )
    )
    await bot.send_message(chat_id=config.chat_id, text=message)


@bot.on_message(filters.command("ping"))
async def handle_message(client: Client, message: Message):
    """Handle incoming messages."""
    await message.reply_text("Pong")


@bot.on_message(filters.command("close_all"))
async def handle_close_all(client: Client, message: Message):
    """Handle the close_all command."""
    # Implement the logic to close all positions using TradeManager
    active_positions = await get_position_manager().get_all_active_positions()
    if not active_positions:
        await message.reply_text("No active positions to close.")
    else:
        await message.reply_text("Closing all positions...")
        trade_manager = get_trade_manager()
        await trade_manager.close_all_positions()
        await message.reply_text("All positions have been closed.")


@bot.on_message(filters.command("pause_all_strategies"))
async def handle_pause(client: Client, message: Message):
    """Handle the pause command."""
    # Implement the logic to pause trading strategies
    await message.reply_text("Pausing trading...")
    await get_runner().pause_all_strategies()
    await message.reply_text("Trading paused.")


@bot.on_message(filters.command("start_strategy"))
async def handle_start_strategy(client: Client, message: Message):
    """Handle the start_strategy command."""
    if len(message.command) < 2:
        await message.reply_text("Usage: /start_strategy <strategy_name>")
        return

    strategy_name = message.command[1]
    await message.reply_text(f"Starting strategy '{strategy_name}'...")
    await get_runner().start_strategy(strategy_name)
    await message.reply_text(f"Strategy '{strategy_name}' started.")


@bot.on_message(filters.command("pause_strategy"))
async def handle_pause_strategy(client: Client, message: Message):
    """Handle the pause_strategy command."""
    if len(message.command) < 2:
        await message.reply_text("Usage: /pause_strategy <strategy_name>")
        return

    strategy_name = message.command[1]
    await message.reply_text(f"Pausing strategy '{strategy_name}'...")
    await get_runner().pause_strategy(strategy_name)
    await message.reply_text(f"Strategy '{strategy_name}' paused.")


@bot.on_message(filters.command("start_all_strategies"))
async def handle_start_all_strategies(client: Client, message: Message):
    """Handle the start_all_strategies command."""
    # Implement the logic to start all trading strategies
    await message.reply_text("Starting trading...")
    await get_runner().start_all_strategies()
    await message.reply_text("Trading started.")


@bot.on_message(filters.command("start"))
async def handle_start(client: Client, message: Message):
    """Handle the start command."""
    # Implement the logic to start trading strategies
    await message.reply_text("Starting bot...")
    await get_runner().start()
    consumer.start()
    await message.reply_text("Bot started.", reply_markup=_get_strategies_keyboard())


@bot.on_message(filters.command("stop"))
async def handle_stop(client: Client, message: Message):
    """Handle the stop command."""
    # Implement the logic to stop trading strategies
    await message.reply_text("Stopping bot...")
    consumer.stop()
    await get_runner().stop()
    await message.reply_text("Bot stopped.")


@bot.on_message(filters.command("help"))
async def handle_help(client: Client, message: Message):
    """Handle the help command."""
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
        "/strategies - List available strategies and status"
    )
    await message.reply_text(help_text)


def _get_strategies_keyboard() -> InlineKeyboardMarkup:
    """Build inline keyboard with Start/Pause buttons for all known strategies."""
    runner = get_runner()
    if not runner or not getattr(runner, "strategies", None):
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton("No strategies available", callback_data="noop")]]
        )

    rows = []
    any_active = False
    any_paused = False
    for name, strat in runner.strategies.items():
        is_active = getattr(strat, "is_listening", False)
        any_active = any_active or is_active
        any_paused = any_paused or (not is_active)

        if is_active:
            # show only Pause button
            rows.append(
                [InlineKeyboardButton(f"Pause {name}", callback_data=f"pause:{name}")]
            )
        else:
            # show only Start button
            rows.append(
                [InlineKeyboardButton(f"Start {name}", callback_data=f"start:{name}")]
            )

    # Add a control row for starting/pausing all (only show relevant actions)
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

    return InlineKeyboardMarkup(rows)


@bot.on_message(filters.command("menu"))
async def handle_menu(client: Client, message: Message):
    """Show inline keyboard for strategy controls."""
    await message.reply_text(
        "Strategy Manager:", reply_markup=_get_strategies_keyboard()
    )


@bot.on_message(filters.command("strategies"))
async def handle_list_strategies(client: Client, message: Message):
    """List available strategies and their status (Active/Paused)."""
    runner = get_runner()
    if not runner or not getattr(runner, "strategies", None):
        await message.reply_text("No strategies configured or runner not initialized.")
        return

    lines = ["Available strategies:"]
    for name, strat in runner.strategies.items():
        status = "Active" if getattr(strat, "is_listening", False) else "Paused"
        extra = None
        if hasattr(strat, "pair"):
            extra = f"pair={getattr(strat, 'pair')}"
        elif hasattr(strat, "assets"):
            extra = f"assets={getattr(strat, 'assets')}"

        if extra:
            lines.append(f"- {name}: {status} ({extra})")
        else:
            lines.append(f"- {name}: {status}")

    await message.reply_text("\n".join(lines))


@bot.on_callback_query()
async def handle_callback(client: Client, callback_query: CallbackQuery):
    """Handles inline keyboard callback queries for strategy control buttons."""
    data = (callback_query.data or "").strip()
    if not data:
        await callback_query.answer("No action specified.")
        return

    runner = get_runner()
    if not runner:
        await callback_query.answer("Runner is not initialized.")
        return

    # Start single strategy: start:<name>
    if data.startswith("start:"):
        name = data.split(":", 1)[1]
        await callback_query.answer(f"Starting {name}...")
        try:
            await runner.start_strategy(name)
            await callback_query.edit_message_text(
                f"✅ Strategy '{name}' started.",
                reply_markup=_get_strategies_keyboard(),
            )
        except Exception as e:  # pragma: no cover - error handling
            await callback_query.edit_message_text(
                f"⚠️ Failed to start '{name}': {e}",
                reply_markup=_get_strategies_keyboard(),
            )
        return

    # Pause single strategy: pause:<name>
    if data.startswith("pause:"):
        name = data.split(":", 1)[1]
        await callback_query.answer(f"Pausing {name}...")
        try:
            await runner.pause_strategy(name)
            await callback_query.edit_message_text(
                f"🛑 Strategy '{name}' paused.", reply_markup=_get_strategies_keyboard()
            )
        except Exception as e:  # pragma: no cover - error handling
            await callback_query.edit_message_text(
                f"⚠️ Failed to pause '{name}': {e}",
                reply_markup=_get_strategies_keyboard(),
            )
        return

    # Start all strategies
    if data == "start_all":
        await callback_query.answer("Starting all strategies...")
        try:
            await runner.start_all_strategies()
            await callback_query.edit_message_text(
                "✅ All strategies started.", reply_markup=_get_strategies_keyboard()
            )
        except Exception as e:  # pragma: no cover - error handling
            await callback_query.edit_message_text(
                f"⚠️ Failed to start all strategies: {e}",
                reply_markup=_get_strategies_keyboard(),
            )
        return

    # Pause all strategies
    if data == "pause_all":
        await callback_query.answer("Pausing all strategies...")
        try:
            await runner.pause_all_strategies()
            await callback_query.edit_message_text(
                "🛑 All strategies paused.", reply_markup=_get_strategies_keyboard()
            )
        except Exception as e:  # pragma: no cover - error handling
            await callback_query.edit_message_text(
                f"⚠️ Failed to pause all strategies: {e}",
                reply_markup=_get_strategies_keyboard(),
            )
        return

    # No operation or unknown command
    if data == "noop":
        await callback_query.answer("No strategies available.")
        return
    await callback_query.answer("Unknown action")


async def startup():
    """Handle the start command."""
    # Implement the logic to start trading strategies
    global consumer
    consumer = RedisStreamConsumer(redis_client=get_redis_client())
    consumer.parser = lambda data: Position(**json.loads(data["data"]))
    consumer.register_callback(TRADES_STREAM, on_position)
    # Send a startup message with the strategies keyboard if chat is configured
    try:
        if config.chat_id:
            await bot.send_message(
                chat_id=config.chat_id,
                text="Trading bot started — strategy manager:",
                reply_markup=_get_strategies_keyboard(),
            )
    except Exception:  # pragma: no cover - best-effort notify, don't crash startup
        # Use logger if available (don't import logger here to keep file local)
        pass
