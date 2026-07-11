"""Telegram bot interface — compatibility shim over :class:`TelegramBotService`."""

from __future__ import annotations

from typing import Any, Optional

from src.trade_manager import TRADES_STREAM
from src.utils.config import TelegramConfig

_trading_bot_instance: Optional[Any] = None


def __getattr__(name: str) -> Any:
    """Lazy exports so importing handlers does not pull Pyrogram at import time."""
    if name in ("TelegramBot", "TelegramBotService"):
        from src.services.telegram_bot_service import TelegramBotService

        return TelegramBotService
    if name == "trading_bot":
        global _trading_bot_instance
        if _trading_bot_instance is None:
            from src.services.telegram_bot_service import TelegramBotService

            _trading_bot_instance = TelegramBotService(TelegramConfig())
        return _trading_bot_instance
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["TRADES_STREAM"]
