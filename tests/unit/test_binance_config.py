"""Unit tests for the unified ``BinanceClientConfig`` and the placeholder guard.

Covers the T-019a collapse (single config with rate_limit / retry /
circuit_breaker configs absorbed) and the T-019b placeholder guard
(see ADR-005 § Decision 2). All env-var binding tests use
``monkeypatch.setenv`` so the suite does not touch the real environment.
"""

from unittest.mock import patch

import pytest
from pydantic import ValidationError

from src.infra.exchange.binance_client import (
    BinanceClient,
    BinanceClientConfig,
    BinanceRestClientConfig,
    _is_placeholder_api_secret,
)
from src.infra.exchange.binance_ws_client import BinanceWebSocketClient


# ---------------------------------------------------------------------------
# _is_placeholder_api_secret — direct coverage of the guard helper
# ---------------------------------------------------------------------------


class TestIsPlaceholderApiSecret:
    def test_empty_string_is_placeholder(self):
        assert _is_placeholder_api_secret("") is True

    def test_whitespace_only_is_not_placeholder(self):
        # The helper only flags empty / "your_*" — whitespace-only is
        # not a `your_*` prefix and will be rejected by Binance as
        # a different error. Documented behaviour.
        assert _is_placeholder_api_secret("   ") is False

    def test_your_prefix_lowercase_is_placeholder(self):
        assert _is_placeholder_api_secret("your_api_key_here") is True

    def test_your_prefix_uppercase_is_placeholder(self):
        assert _is_placeholder_api_secret("YOUR_API_KEY_HERE") is True

    def test_your_prefix_mixed_case_is_placeholder(self):
        assert _is_placeholder_api_secret("Your_Secret_Key") is True

    def test_your_prefix_with_leading_whitespace_is_placeholder(self):
        assert _is_placeholder_api_secret("  your_key  ") is True

    def test_real_key_is_not_placeholder(self):
        assert _is_placeholder_api_secret("zXr3sxeWTPnC2X7eedNvPVslUcclQ5GWlqx") is False

    def test_real_key_that_happens_to_contain_your_is_not_placeholder(self):
        # "your" appears mid-string, not as a prefix — must NOT be flagged
        assert _is_placeholder_api_secret("notyourkey_but_real") is False

    def test_placeholder_keyword_other_than_your_is_not_placeholder(self):
        # The helper is intentionally narrow — it only matches "your_*".
        # Documented in ADR-005 § Decision 2.
        assert _is_placeholder_api_secret("placeholder_key") is False
        assert _is_placeholder_api_secret("xxxx_api_key") is False
        assert _is_placeholder_api_secret("<api_key>") is False


# ---------------------------------------------------------------------------
# BinanceClientConfig — collapsed unified config (T-019a)
# ---------------------------------------------------------------------------


class TestUnifiedConfig:
    def test_unified_config_holds_rate_limit_retry_circuit_breaker(self):
        """The rate_limit / retry / circuit_breaker configs live on
        ``BinanceClientConfig`` directly (absorbed from the deleted
        ``BinanceRestClientConfig`` subclass).
        """
        cfg = BinanceClientConfig()
        assert hasattr(cfg, "rate_limit_config")
        assert hasattr(cfg, "retry_config")
        assert hasattr(cfg, "circuit_breaker_config")

    def test_binance_rest_client_config_is_a_back_compat_alias(self):
        """``BinanceRestClientConfig`` remains a valid import path so
        the dozen ad-hoc ``scripts/`` tools and integration-test
        fixtures keep working.
        """
        assert issubclass(BinanceRestClientConfig, BinanceClientConfig)

        cfg = BinanceRestClientConfig(
            testnet_api_key="k",
            testnet_api_secret="s",
            live_api_key="lk",
            live_api_secret="ls",
        )
        assert cfg.api_key == "k"
        assert cfg.api_secret == "s"
        assert cfg.rate_limit_config is not None


class TestApiKeySelection:
    def test_api_key_returns_testnet_key_when_testnet_true(self):
        cfg = BinanceClientConfig(
            testnet_api_key="tk",
            testnet_api_secret="ts",
            live_api_key="lk",
            live_api_secret="ls",
            testnet=True,
        )
        assert cfg.api_key == "tk"
        assert cfg.api_secret == "ts"

    def test_api_key_returns_live_key_when_testnet_false(self):
        cfg = BinanceClientConfig(
            testnet_api_key="tk",
            testnet_api_secret="ts",
            live_api_key="lk",
            live_api_secret="ls",
            testnet=False,
        )
        assert cfg.api_key == "lk"
        assert cfg.api_secret == "ls"

    def test_default_testnet_is_true_so_default_keys_are_testnet(self):
        cfg = BinanceClientConfig(
            testnet_api_key="tk",
            testnet_api_secret="ts",
            live_api_key="lk",
            live_api_secret="ls",
        )
        assert cfg.testnet is True
        assert cfg.api_key == "tk"


class TestEnvVarBinding:
    """Verify the ``BINANCE_<FIELD>`` env-var convention works end-to-end.

    These are the only env vars ``BinanceClientConfig`` should pick up
    after the T-019e clean break. The old ``BINANCE_TESTNET_API_KEY`` /
    ``BINANCE_LIVE_API_KEY`` etc. are intentionally ignored.
    """

    def test_nested_delimiter_binds_testnet_api_key(self, monkeypatch):
        # BinanceClientConfig has env_prefix="binance_" + env_nested_delimiter="__".
        # Top-level field `testnet_api_key` binds to BINANCE_TESTNET_API_KEY
        # (prefix becomes "binance_", field is `testnet_api_key`; the `__`
        # delimiter is only used for nested fields, not flat ones).
        monkeypatch.setenv("BINANCE_TESTNET_API_KEY", "env_testnet_key")
        monkeypatch.setenv("BINANCE_TESTNET_API_SECRET", "env_testnet_secret")
        cfg = BinanceClientConfig()
        assert cfg.testnet_api_key == "env_testnet_key"
        assert cfg.testnet_api_secret == "env_testnet_secret"

    def test_nested_delimiter_binds_live_api_key(self, monkeypatch):
        monkeypatch.setenv("BINANCE_LIVE_API_KEY", "env_live_key")
        monkeypatch.setenv("BINANCE_LIVE_API_SECRET", "env_live_secret")
        cfg = BinanceClientConfig()
        assert cfg.live_api_key == "env_live_key"
        assert cfg.live_api_secret == "env_live_secret"

    def test_nested_delimiter_binds_testnet_flag(self, monkeypatch):
        monkeypatch.setenv("BINANCE_TESTNET", "false")
        cfg = BinanceClientConfig()
        assert cfg.testnet is False

    def test_nested_delimiter_binds_sdk(self, monkeypatch):
        monkeypatch.setenv("BINANCE_SDK", "spot")
        cfg = BinanceClientConfig()
        assert cfg.sdk == "spot"

    def test_legacy_misnamed_env_vars_are_ignored(self, monkeypatch):
        """Pre-T-019 templates used wrong names (``BINANCE_API_KEY``,
        ``BINANCE_USE_TESTNET``, ``BINANCE_API_SECRET``). They never
        bound to a real field and still don't. The canonical
        ``BINANCE_<FIELD>`` form is the only one that works.
        """
        # Use uniquely-named wrong vars that no other test sets, so
        # the assertion holds even if ``testnet_api_key`` has been
        # populated elsewhere in the same session.
        sentinel_live = "legacy_misnamed_live_key_sentinel"
        sentinel_test = "legacy_misnamed_test_key_sentinel"
        monkeypatch.setenv("BINANCE_API_KEY", sentinel_test)
        monkeypatch.setenv("BINANCE_API_SECRET", "legacy_misnamed_secret_sentinel")
        monkeypatch.setenv("BINANCE_USE_TESTNET", "false")
        # Also seed the canonical names with distinct values so we
        # can confirm they override the legacy names rather than
        # the other way around.
        monkeypatch.setenv("BINANCE_LIVE_API_KEY", sentinel_live)
        cfg = BinanceClientConfig()
        assert cfg.live_api_key == sentinel_live
        # And confirm a wrong-name env var that happens to look
        # like the field name does not bind to a different field:
        # the legacy ``BINANCE_API_KEY`` value should not appear in
        # any of the four credential fields.
        for field in (
            "testnet_api_key",
            "testnet_api_secret",
            "live_api_key",
            "live_api_secret",
        ):
            assert getattr(cfg, field) != sentinel_test
            assert getattr(cfg, field) != "legacy_misnamed_secret_sentinel"
        # ``BINANCE_USE_TESTNET`` is the wrong name; the canonical
        # flag is ``testnet`` and defaults to True.
        assert cfg.testnet is True

    def test_nested_delimiter_binds_nested_rate_limit_config(self, monkeypatch):
        """``__`` is the nested delimiter; reaching a sub-field uses
        ``BINANCE_<NESTED>__<FIELD>`` (e.g.
        ``BINANCE_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE``).
        """
        monkeypatch.setenv("BINANCE_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE", "1500")
        cfg = BinanceClientConfig()
        assert cfg.rate_limit_config.limit_per_minute == 1500


# ---------------------------------------------------------------------------
# BinanceClient.__init__ — placeholder guard end-to-end
# ---------------------------------------------------------------------------


def _valid_config() -> BinanceRestClientConfig:
    return BinanceRestClientConfig(
        testnet_api_key="real_testnet_key",
        testnet_api_secret="real_testnet_secret",
        live_api_key="real_live_key",
        live_api_secret="real_live_secret",
    )


class TestBinanceClientPlaceholderGuard:
    def test_constructor_accepts_real_credentials(self):
        client = BinanceClient(_valid_config())
        assert client.config is not None
        assert client.config.api_key == "real_testnet_key"

    def test_constructor_rejects_empty_api_key(self):
        cfg = _valid_config()
        cfg.testnet_api_key = ""
        with pytest.raises(ValueError, match="API key and secret are required"):
            BinanceClient(cfg)

    def test_constructor_rejects_empty_api_secret(self):
        cfg = _valid_config()
        cfg.testnet_api_secret = ""
        with pytest.raises(ValueError, match="API key and secret are required"):
            BinanceClient(cfg)

    def test_constructor_rejects_placeholder_api_key(self):
        cfg = _valid_config()
        cfg.testnet_api_key = "your_testnet_api_key_here"
        with pytest.raises(ValueError, match="API key and secret are required"):
            BinanceClient(cfg)

    def test_constructor_rejects_placeholder_api_secret(self):
        cfg = _valid_config()
        cfg.testnet_api_secret = "your_testnet_secret_here"
        with pytest.raises(ValueError, match="API key and secret are required"):
            BinanceClient(cfg)

    def test_constructor_rejects_placeholder_even_when_testnet_false(self):
        """Live mode must also reject placeholders — the old code only
        checked truthiness and would happily try ``live_api_key =
        "your_live_api_key_here"`` against production Binance.
        """
        cfg = _valid_config()
        cfg.testnet = False
        cfg.live_api_key = "your_live_api_key_here"
        with pytest.raises(ValueError, match="API key and secret are required"):
            BinanceClient(cfg)

    def test_error_message_names_the_env_vars_to_set(self):
        """Operator-facing error must point at the env vars, not the
        Python attribute path.
        """
        cfg = _valid_config()
        cfg.testnet_api_key = "your_testnet_api_key_here"
        with pytest.raises(ValueError) as exc_info:
            BinanceClient(cfg)
        msg = str(exc_info.value)
        assert "BINANCE_TESTNET_API_KEY" in msg
        assert "BINANCE_LIVE_API_KEY" in msg

    def test_pydantic_validation_rejects_placeholder_via_field_validator(self):
        """Belt-and-braces: a hand-constructed config with a
        ``your_*`` value should be caught at config construction, not
        only at ``BinanceClient.__init__``. Pydantic's field
        validators are the canonical place for this, but the current
        design (T-019) only enforces in ``__init__`` — this test
        documents the contract.
        """
        # The current contract is: construction succeeds, __init__
        # raises. If a future change moves the check to the model,
        # update this test to assert the ValidationError.
        cfg = BinanceClientConfig(
            testnet_api_key="your_key",
            testnet_api_secret="your_secret",
            live_api_key="real_live",
            live_api_secret="real_live_secret",
        )
        assert cfg.testnet_api_key == "your_key"  # config construction passes
        with pytest.raises(ValueError):
            BinanceClient(cfg)


# ---------------------------------------------------------------------------
# BinanceWebSocketClient._build_ws_url — the only sdk / testnet branching
# left in the public surface (covers the renames from T-019c)
# ---------------------------------------------------------------------------


class TestWsUrlBuilder:
    """Regression for the URL matrix. The builder is a static method
    but the public path is through the WebSocket client's
    ``watch_ticker`` → ``_build_ws_url``; we hit it via the static
    method directly for fast unit tests.
    """

    def test_testnet_futures_url(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT", "ETHUSDT"], "bookTicker", is_futures=True, testnet=True
        )
        assert url.startswith("wss://stream.binancefuture.com/stream?streams=")
        assert "btcusdt@bookTicker" in url
        assert "ethusdt@bookTicker" in url

    def test_testnet_spot_url(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "bookTicker", is_futures=False, testnet=True
        )
        assert url.startswith("wss://testnet.binance.vision/stream?streams=")
        assert "btcusdt@bookTicker" in url

    def test_live_futures_url(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "bookTicker", is_futures=True, testnet=False
        )
        assert url.startswith("wss://fstream.binance.com/stream?streams=")

    def test_live_spot_url(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "bookTicker", is_futures=False, testnet=False
        )
        assert url.startswith("wss://stream.binance.com:9443/stream?streams=")

    def test_url_lowercases_symbols(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT", "ETHUSDT"], "bookTicker", is_futures=True, testnet=True
        )
        # Builder lowercases the symbol portion; the stream suffix
        # (``bookTicker``) is passed through as-is — Binance
        # stream names are camelCase.
        assert "BTCUSDT" not in url
        assert "btcusdt@bookTicker" in url

    def test_url_handles_single_symbol(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "markPrice", is_futures=True, testnet=True
        )
        assert "btcusdt@markPrice" in url

    def test_url_preserves_update_stream_name_case(self):
        # The stream suffix is preserved case-by-case. Binance treats
        # stream names case-sensitively.
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "aggTrade", is_futures=True, testnet=False
        )
        assert "btcusdt@aggTrade" in url


# ---------------------------------------------------------------------------
# BinanceClient (REST) — exercise the deleted set_testnet is gone, and the
# new sdk field flows through
# ---------------------------------------------------------------------------


class TestBinanceClientSlimmed:
    def test_set_testnet_method_is_gone(self):
        """T-019b deleted ``BinanceClient.set_testnet``. Mode switching
        is now an exclusive concern of ``Runner.switch_mode``.
        """
        assert not hasattr(BinanceClient, "set_testnet")

    def test_sdk_field_is_on_config(self):
        cfg = _valid_config()
        assert cfg.sdk == "futures"
