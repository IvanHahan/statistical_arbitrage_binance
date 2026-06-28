"""Telegram bot package.

The bot instance is constructed lazily — ``from src.telegram_bot import
trading_bot`` does not build a ``TelegramBot`` at import time. See
``src.telegram_bot.bot.__getattr__`` for the PEP 562 module-level lazy
accessor.
"""

from .bot import TelegramBot  # noqa: F401  (re-exported for type checkers / IDEs)

__all__ = ["TelegramBot"]
