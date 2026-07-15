"""Unit tests for Telegram bot outbound message helpers.

Covers:
- ``TelegramBotService.send_notification`` calls ``bot.send_message``
  with the right ``chat_id`` and ``text``
- ``TelegramBotService.send_notification`` swallows transport errors
- ``parse_telegram_notification`` round-trips the standard payload shape
"""

import json
from typing import Any, Dict
from unittest.mock import MagicMock

import pytest

from src.domain import TelegramNotification
from src.services.event_bus.payloads import parse_telegram_notification
from src.services.telegram_bot_service import TelegramBotService


def _build_bot(monkeypatch) -> TelegramBotService:
    """Construct a TelegramBotService with Pyrogram ``Client`` mocked."""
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
    return TelegramBotService(cfg)


@pytest.mark.asyncio
async def test_send_notification_calls_send_message(monkeypatch) -> None:
    bot = _build_bot(monkeypatch)

    captured: Dict[str, Any] = {}

    async def _fake_send_message(chat_id, text):
        captured["chat_id"] = chat_id
        captured["text"] = text

    bot.bot.send_message = _fake_send_message  # type: ignore[assignment]

    await bot.send_notification(TelegramNotification(text="alert!", level="error"))
    assert captured == {
        "chat_id": bot.config.chat_id,
        "text": "alert!",
    }


@pytest.mark.asyncio
async def test_send_notification_swallows_send_errors(monkeypatch) -> None:
    """Transport failures must not propagate (best-effort)."""
    bot = _build_bot(monkeypatch)

    async def _exploding_send_message(chat_id, text):
        raise RuntimeError("telegram offline")

    bot.bot.send_message = _exploding_send_message  # type: ignore[assignment]

    await bot.send_notification(TelegramNotification(text="x", level="info"))


def test_parse_telegram_notification_data_shape() -> None:
    """The JSON round-trip shape consumed by the notifier."""
    raw: Dict[str, str] = {"data": json.dumps({"text": "abc", "level": "error"})}
    n = parse_telegram_notification(raw)
    assert n.text == "abc"
    assert n.level == "error"
