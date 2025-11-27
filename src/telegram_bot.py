"""Telegram bot interface using Pyrogram."""

from pyrogram import Client, filters
from pyrogram.types import Message

from src.position_manager import get_position_manager
from src.runner import get_runner
from src.trade_manager import get_trade_manager
from src.utils.config import TelegramConfig

config = TelegramConfig()
bot = Client(
    "trading_bot",
    api_id=config.api_id,
    api_hash=config.api_hash,
    bot_token=config.bot_token,
)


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


@bot.on_message(filters.command("pause"))
async def handle_pause(client: Client, message: Message):
    """Handle the pause command."""
    # Implement the logic to pause trading strategies
    await message.reply_text("Pausing bot...")
    await get_runner().pause()
    await message.reply_text("Bot paused.")


@bot.on_message(filters.command("start"))
async def handle_pause(client: Client, message: Message):
    """Handle the pause command."""
    # Implement the logic to pause trading strategies
    await message.reply_text("Starting bot...")
    await get_runner().start()
    await message.reply_text("Bot Started.")
