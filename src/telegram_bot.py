"""Telegram bot interface using Pyrogram."""

import json

from pyrogram import Client, filters
from pyrogram.types import Message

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
    await message.reply_text("Bot started.")


@bot.on_message(filters.command("stop"))
async def handle_stop(client: Client, message: Message):
    """Handle the stop command."""
    # Implement the logic to stop trading strategies
    await message.reply_text("Stopping bot...")
    consumer.stop()
    await get_runner().stop()
    await message.reply_text("Bot stopped.")


async def startup():
    """Handle the start command."""
    # Implement the logic to start trading strategies
    global consumer
    consumer = RedisStreamConsumer(redis_client=get_redis_client())
    consumer.parser = lambda data: Position(**json.loads(data["data"]))
    consumer.register_callback(TRADES_STREAM, on_position)
