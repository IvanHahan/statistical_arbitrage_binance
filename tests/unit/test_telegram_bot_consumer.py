"""Unit tests for the Telegram bot's stream consumer wiring.

Covers:
- ``TelegramBot._setup_consumer`` registers a callback on both
  ``TRADES_STREAM`` and ``StreamKey.TELEGRAM_NOTIFY`` (binding contract
  per ADR-007 § Decision 3)
- The ``telegram:notify`` callback's parser round-trips a
  ``TelegramNotification`` correctly
- ``TelegramBot.on_telegram_notification`` calls ``bot.send_message``
  with the right ``chat_id`` and ``text``
- ``TelegramBot.on_telegram_notification`` swallows transport errors
  (does not propagate)
- ``TelegramBot`` is a ``TelegramNotificationListener`` (subclass
  relationship)
"""

import json
from typing import Any, Dict, List, Tuple
from unittest.mock import MagicMock

import pytest

from src.domain import TelegramNotification
from src.streams.listeners import (
    StreamKey,
    TelegramNotificationListener,
    parse_telegram_notification,
)
from src.telegram_bot.bot import TRADES_STREAM, TelegramBot

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_bot(monkeypatch) -> TelegramBot:
    """Construct a TelegramBot with Pyrogram ``Client`` mocked.

    Pyrogram's ``Client`` requires a real Telegram api_id/hash and
    a network-bound dispatcher. We replace the symbol in the bot
    module's namespace with a MagicMock for the duration of the
    test, then build the bot normally so the public surface
    (``_setup_consumer``) is exercised for real.
    """
    from src.utils.config import TelegramConfig

    cfg = TelegramConfig(
        api_id="1",
        api_hash="a" * 32,
        bot_token="0:0",
        chat_id="1",
    )
    fake_client_cls = MagicMock()
    fake_client = MagicMock()
    fake_client.is_connected = False
    fake_client_cls.return_value = fake_client

    monkeypatch.setattr("src.services.telegram_bot_service.Client", fake_client_cls)
    # ``_setup_consumer`` bails out when the global redis client is unset; feed
    # it a dummy so the callback wiring under test is exercised without a
    # real redis connection.
    monkeypatch.setattr(
        "src.services.telegram_bot_service.get_redis_client", lambda: MagicMock()
    )
    return TelegramBot(cfg)


def _captured_callbacks(
    bot: TelegramBot,
) -> Dict[str, List[Tuple[Any, Any]]]:
    """Read the consumer's ``_callbacks`` mapping (post-_setup_consumer)."""
    assert bot.consumer is not None
    return bot.consumer._callbacks


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------


def test_telegram_bot_is_telegram_notification_listener() -> None:
    """Subclassing is the documentation/intent marker (ADR-007 § Decision 4)."""
    assert issubclass(TelegramBot, TelegramNotificationListener)


def test_setup_consumer_registers_both_callbacks(monkeypatch) -> None:
    bot = _build_bot(monkeypatch)
    bot._setup_consumer()

    callbacks = _captured_callbacks(bot)

    # Pre-existing position-update registration.
    assert TRADES_STREAM in callbacks
    assert len(callbacks[TRADES_STREAM]) == 1

    # New telegram:notify registration — the binding contract.
    assert StreamKey.TELEGRAM_NOTIFY in callbacks
    assert len(callbacks[StreamKey.TELEGRAM_NOTIFY]) == 1

    callback, _parser = callbacks[StreamKey.TELEGRAM_NOTIFY][0]
    assert callback == bot.on_telegram_notification


def test_setup_consumer_parser_round_trips_telegram_notification(
    monkeypatch,
) -> None:
    """The parser registered for ``telegram:notify`` produces a real
    ``TelegramNotification`` from the standard ``data`` payload."""
    bot = _build_bot(monkeypatch)
    bot._setup_consumer()

    callbacks = _captured_callbacks(bot)
    _callback, parser = callbacks[StreamKey.TELEGRAM_NOTIFY][0]
    assert parser is parse_telegram_notification

    raw: Dict[str, str] = {
        "data": TelegramNotification(
            text="hello operator", level="warning"
        ).model_dump_json()
    }
    notification = parser(raw)
    assert notification == TelegramNotification(text="hello operator", level="warning")


# ---------------------------------------------------------------------------
# on_telegram_notification
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_telegram_notification_calls_send_message(
    monkeypatch,
) -> None:
    bot = _build_bot(monkeypatch)

    captured: Dict[str, Any] = {}

    async def _fake_send_message(chat_id, text):
        captured["chat_id"] = chat_id
        captured["text"] = text

    bot.bot.send_message = _fake_send_message  # type: ignore[assignment]

    await bot.on_telegram_notification(
        TelegramNotification(text="alert!", level="error")
    )
    assert captured == {
        "chat_id": bot.config.chat_id,
        "text": "alert!",
    }


@pytest.mark.asyncio
async def test_on_telegram_notification_swallows_send_errors(
    monkeypatch,
) -> None:
    """Transport failures must not propagate (best-effort)."""
    bot = _build_bot(monkeypatch)

    async def _exploding_send_message(chat_id, text):
        raise RuntimeError("telegram offline")

    bot.bot.send_message = _exploding_send_message  # type: ignore[assignment]

    # Should not raise.
    await bot.on_telegram_notification(TelegramNotification(text="x", level="info"))


# ---------------------------------------------------------------------------
# Module-level invariant
# ---------------------------------------------------------------------------


def test_parse_telegram_notification_data_shape() -> None:
    """The parser is the same one used by the consumer wiring test;
    double-check the JSON round-trip shape it consumes.
    """
    raw: Dict[str, str] = {"data": json.dumps({"text": "abc", "level": "error"})}
    n = parse_telegram_notification(raw)
    assert n.text == "abc"
    assert n.level == "error"
