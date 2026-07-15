"""Telegram bot package.

The bot service lives in ``src.services.telegram_bot_service``. This
package keeps handlers, keyboards, and a thin compatibility shim in
``bot.py`` for legacy imports.
"""

from __future__ import annotations

from typing import Any


def __getattr__(name: str) -> Any:
    if name == "TelegramBot":
        from src.services.telegram_bot_service import TelegramBotService

        return TelegramBotService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["TelegramBot"]
