"""Tests for the collapsed TelegramConfig model (T-034b step 5+6).

Per ADR-011, the two-image deployment model means there is one bot
per image, with its own single credential set. The fields are direct
(not per-mode) and bound from the image's env vars at build time.
There is no mode flag and no active() helper — each image carries
only the creds it needs.
"""

import pytest

from src.utils.config import TelegramConfig


class TestTelegramConfigDefaults:
    def test_default_bot_token(self):
        assert TelegramConfig().bot_token == ""

    def test_default_api_id(self):
        assert TelegramConfig().api_id == ""

    def test_default_api_hash(self):
        assert TelegramConfig().api_hash == ""

    def test_default_chat_id(self):
        assert TelegramConfig().chat_id == ""


class TestTelegramConfigConstructor:
    def test_construct_with_kwargs(self):
        cfg = TelegramConfig(
            bot_token="0:0", api_id="1", api_hash="a" * 32, chat_id="1"
        )
        assert cfg.bot_token == "0:0"
        assert cfg.api_id == "1"
        assert cfg.api_hash == "a" * 32
        assert cfg.chat_id == "1"


class TestTelegramConfigEnvBinding:
    def test_bot_token_binds_from_TELEGRAM_BOT_TOKEN(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "env-token")
        cfg = TelegramConfig()
        assert cfg.bot_token == "env-token"

    def test_api_id_binds_from_TELEGRAM_API_ID(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_API_ID", "env-id")
        cfg = TelegramConfig()
        assert cfg.api_id == "env-id"

    def test_api_hash_binds_from_TELEGRAM_API_HASH(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_API_HASH", "env-hash")
        cfg = TelegramConfig()
        assert cfg.api_hash == "env-hash"

    def test_chat_id_binds_from_TELEGRAM_CHAT_ID(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "env-chat")
        cfg = TelegramConfig()
        assert cfg.chat_id == "env-chat"


class TestTelegramConfigNoModeOrActive:
    """Pre-flight regression: there is no mode field and no active()
    helper on TelegramConfig. The two-image model means each image
    carries only its own creds (no per-mode pair, no runtime switch)."""

    def test_no_mode_field(self):
        cfg = TelegramConfig()
        assert not hasattr(cfg, "mode"), (
            "TelegramConfig must not carry a `mode` field; each image "
            "has only its own creds (T-034b step 5+6 redesign)."
        )

    def test_no_active_method(self):
        cfg = TelegramConfig()
        assert not hasattr(cfg, "active"), (
            "TelegramConfig must not carry an `active()` helper; the "
            "config is a single direct set, not a per-mode pair."
        )
