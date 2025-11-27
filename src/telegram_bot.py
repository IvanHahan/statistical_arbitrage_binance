"""Telegram bot interface using Pyrogram."""

from pyrogram import Client, filters
from pyrogram.types import Message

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
