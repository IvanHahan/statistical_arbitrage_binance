"""Tests for the per-mode TelegramConfig model (T-034b step 5+6).

Per ADR-011 § D5, the config carries a parallel testnet_*/live_* set of
credentials and a mode field; TelegramBot reads config.active() to get
the active 4-tuple. There is one bot per image (TelegramConfig carries
both sets; the image's MODE env var selects the active one at build
time). The single-credential fields (bot_token, api_id, api_hash,
chat_id) are gone.
"""

import pytest

from src.utils.config import ActiveTelegramCreds, TelegramConfig


class TestTelegramConfigDefaults:
    def test_default_mode_is_testnet(self):
        assert TelegramConfig().mode == "testnet"

    def test_default_testnet_creds_are_empty(self):
        cfg = TelegramConfig()
        assert cfg.testnet_bot_token == ""
        assert cfg.testnet_api_id == ""
        assert cfg.testnet_api_hash == ""
        assert cfg.testnet_chat_id == ""

    def test_default_live_creds_are_empty(self):
        cfg = TelegramConfig()
        assert cfg.live_bot_token == ""
        assert cfg.live_api_id == ""
        assert cfg.live_api_hash == ""
        assert cfg.live_chat_id == ""


class TestTelegramConfigActive:
    def test_active_returns_testnet_creds_by_default(self):
        cfg = TelegramConfig(
            testnet_bot_token="tkn",
            testnet_api_id="111",
            testnet_api_hash="ahash",
            testnet_chat_id="1",
            live_bot_token="lkn",
            live_api_id="999",
            live_api_hash="lhash",
            live_chat_id="2",
        )
        active = cfg.active()
        assert active == ActiveTelegramCreds(
            bot_token="tkn", api_id="111", api_hash="ahash", chat_id="1"
        )

    def test_active_returns_testnet_creds_when_mode_explicitly_testnet(self):
        cfg = TelegramConfig(
            mode="testnet",
            testnet_bot_token="tkn",
            testnet_api_id="111",
            testnet_api_hash="ahash",
            testnet_chat_id="1",
            live_bot_token="lkn",
            live_api_id="999",
            live_api_hash="lhash",
            live_chat_id="2",
        )
        active = cfg.active()
        assert active.bot_token == "tkn"
        assert active.api_id == "111"
        assert active.api_hash == "ahash"
        assert active.chat_id == "1"

    def test_active_returns_live_creds_when_mode_live(self):
        cfg = TelegramConfig(
            mode="live",
            testnet_bot_token="tkn",
            testnet_api_id="111",
            testnet_api_hash="ahash",
            testnet_chat_id="1",
            live_bot_token="lkn",
            live_api_id="999",
            live_api_hash="lhash",
            live_chat_id="2",
        )
        active = cfg.active()
        assert active.bot_token == "lkn"
        assert active.api_id == "999"
        assert active.api_hash == "lhash"
        assert active.chat_id == "2"


class TestTelegramConfigEnvBinding:
    def test_testnet_bot_token_binds_from_env(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_TESTNET_BOT_TOKEN", "env-tkn")
        cfg = TelegramConfig()
        assert cfg.testnet_bot_token == "env-tkn"

    def test_live_bot_token_binds_from_env(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_LIVE_BOT_TOKEN", "env-lkn")
        cfg = TelegramConfig()
        assert cfg.live_bot_token == "env-lkn"

    def test_testnet_chat_id_binds_from_env(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_TESTNET_CHAT_ID", "env-chat-1")
        cfg = TelegramConfig()
        assert cfg.testnet_chat_id == "env-chat-1"

    def test_live_chat_id_binds_from_env(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_LIVE_CHAT_ID", "env-chat-2")
        cfg = TelegramConfig()
        assert cfg.live_chat_id == "env-chat-2"


class TestTelegramConfigSingleFieldsGone:
    """Pre-flight regression: the 4 single fields are gone."""

    @pytest.mark.parametrize(
        "field_name",
        ["bot_token", "api_id", "api_hash", "chat_id"],
    )
    def test_single_field_does_not_exist(self, field_name):
        cfg = TelegramConfig()
        assert not hasattr(cfg, field_name), (
            f"TelegramConfig must not carry the single field "
            f"{field_name!r} (T-034b step 5); the config is per-mode."
        )


class TestTelegramConfigInvalidMode:
    def test_invalid_mode_raises(self):
        with pytest.raises(ValueError):
            TelegramConfig(mode="staging")
