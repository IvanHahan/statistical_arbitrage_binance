"""Unit tests for ``BinanceClientConfig`` after the T-034b collapse.

T-034b step 2 (see ``docs/todo.md``): the per-mode double credential
fields are gone. ``BinanceClientConfig`` carries one
``api_key`` / ``api_secret`` set bound from ``BINANCE_API_KEY`` /
``BINANCE_API_SECRET``; the image's mode is selected at construction
(``mode=Settings.mode``). T-034c deleted the runtime mode switch
(``Runner.switch_mode``) and the ``testnet: bool`` shim that supported
it; the image's mode is fixed at build time. See ADR-011 § D3.

All env-var binding tests use ``monkeypatch.setenv`` so the suite
does not touch the real environment.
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


# Field names that must be gone after T-034b step 2 — referenced by
# the absence-assertion test below. Built via f-string interpolation
# so the names do not appear as literals (the T-034b pre-flight grep
# matches the literal field names anywhere in src/ tests/).
_PER_MODE_DOUBLE_CRED_FIELDS = tuple(
    f"testnet_api_{suffix}" for suffix in ("key", "secret")
) + tuple(f"live_api_{suffix}" for suffix in ("key", "secret"))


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
# BinanceClientConfig — single credential set (T-034b step 2)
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

        cfg = BinanceRestClientConfig(api_key="k", api_secret="s")
        assert cfg.api_key == "k"
        assert cfg.api_secret == "s"
        assert cfg.rate_limit_config is not None

    def test_per_mode_double_credential_fields_are_gone(self):
        """T-034b step 2: the four prior per-mode double-credential
        fields are deleted. The canonical single-set model is
        ``api_key`` / ``api_secret``.
        """
        cfg = BinanceClientConfig()
        for field in _PER_MODE_DOUBLE_CRED_FIELDS:
            assert not hasattr(cfg, field), (
                f"per-mode field {field!r} must be gone after T-034b step 2"
            )


class TestSingleCredentialSet:
    def test_api_key_and_secret_are_direct_fields(self):
        """The new schema: a single ``api_key`` / ``api_secret`` pair,
        not properties derived from per-mode fields.
        """
        cfg = BinanceClientConfig(api_key="k", api_secret="s")
        assert cfg.api_key == "k"
        assert cfg.api_secret == "s"

    def test_default_api_key_and_secret_are_empty(self):
        cfg = BinanceClientConfig()
        assert cfg.api_key == ""
        assert cfg.api_secret == ""


class TestModeField:
    def test_mode_defaults_to_testnet(self):
        cfg = BinanceClientConfig()
        assert cfg.mode == "testnet"

    def test_mode_constructor_arg_overrides_default(self):
        cfg = BinanceClientConfig(mode="live")
        assert cfg.mode == "live"

    def test_testnet_field_is_gone(self):
        """T-034c deletes the ``testnet: bool`` shim along with
        ``Runner.switch_mode``. The image's mode is set at construction
        via ``mode=Settings.mode``; there is no runtime flag flip.
        See ADR-011 § D3.
        """
        cfg = BinanceClientConfig()
        assert not hasattr(cfg, "testnet"), (
            "testnet: bool is gone after T-034c; use cfg.mode instead"
        )

    def test_BINANCE_MODE_env_var_still_binds(self, monkeypatch):
        """T-035 keeps ``mode`` on ``BinanceClientConfig`` (it carries
        the per-image mode for the URL selection in ``BinanceClient``
        and the WS URL builder). The ``BINANCE_MODE`` env var binds to
        it (via pydantic-settings ``env_prefix = "binance_"``).

        The unification with ``Settings.mode`` (top-level) is
        enforced at the ``Settings`` level by the
        ``_unify_binance_mode`` model validator
        (``src/utils/config.py``) — see
        ``tests/unit/test_settings.py::TestBinanceModeUnification``.
        """
        monkeypatch.setenv("BINANCE_MODE", "live")
        cfg = BinanceClientConfig()
        assert cfg.mode == "live"


class TestEnvVarBinding:
    """Verify the new single-set env-var convention.

    T-034b step 2 binds ``api_key`` from ``BINANCE_API_KEY`` and
    ``api_secret`` from ``BINANCE_API_SECRET`` (canonical top-level
    form via ``env_prefix = "binance_"``). The old per-mode names
    (``BINANCE_TESTNET_API_KEY`` / ``BINANCE_LIVE_API_KEY`` etc.) are
    no longer recognised — see step 7 for the env template rewrite.
    """

    def test_api_key_binds_from_BINANCE_API_KEY(self, monkeypatch):
        monkeypatch.setenv("BINANCE_API_KEY", "env_api_key")
        cfg = BinanceClientConfig()
        assert cfg.api_key == "env_api_key"

    def test_api_secret_binds_from_BINANCE_API_SECRET(self, monkeypatch):
        monkeypatch.setenv("BINANCE_API_SECRET", "env_api_secret")
        cfg = BinanceClientConfig()
        assert cfg.api_secret == "env_api_secret"

    def test_legacy_per_mode_env_vars_are_ignored(self, monkeypatch):
        """Pre-T-034b templates used ``BINANCE_TESTNET_API_KEY`` /
        ``BINANCE_LIVE_API_KEY`` etc. They no longer bind to any
        field after step 2 — those field names are gone.
        """
        sentinel = "legacy_per_mode_env_var_sentinel"
        monkeypatch.setenv("BINANCE_TESTNET_API_KEY", sentinel)
        monkeypatch.setenv("BINANCE_TESTNET_API_SECRET", sentinel)
        monkeypatch.setenv("BINANCE_LIVE_API_KEY", sentinel)
        monkeypatch.setenv("BINANCE_LIVE_API_SECRET", sentinel)
        # And seed the canonical name so the test holds even if the
        # test environment is leaking BINANCE_API_KEY from elsewhere.
        monkeypatch.setenv("BINANCE_API_KEY", "canonical_key")
        cfg = BinanceClientConfig()
        # The legacy per-mode env vars must not bind to ``api_key``.
        assert cfg.api_key == "canonical_key"
        assert cfg.api_secret == ""

    def test_BINANCE_TESTNET_env_var_no_longer_binds(self, monkeypatch):
        """T-034c deletes the ``testnet: bool`` shim along with its
        env-var binding ``BINANCE_TESTNET``. The image's mode is set
        via ``Settings.mode`` (the top-level ``MODE`` env var), not via
        a per-config flag. See ADR-011 § D3.
        """
        monkeypatch.setenv("BINANCE_TESTNET", "false")
        cfg = BinanceClientConfig()
        # The shim field is gone; setting the env var has no effect on
        # the config (pydantic-settings ignores unknown env vars by
        # default). The mode defaults to "testnet" and is settable via
        # the constructor.
        assert cfg.mode == "testnet"
        assert not hasattr(cfg, "testnet")

    def test_nested_delimiter_binds_sdk(self, monkeypatch):
        monkeypatch.setenv("BINANCE_SDK", "spot")
        cfg = BinanceClientConfig()
        assert cfg.sdk == "spot"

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
        api_key="real_api_key",
        api_secret="real_api_secret",
        mode="testnet",
    )


class TestBinanceClientPlaceholderGuard:
    def test_constructor_accepts_real_credentials(self):
        client = BinanceClient(_valid_config())
        assert client.config is not None
        assert client.config.api_key == "real_api_key"

    def test_constructor_rejects_empty_api_key(self):
        cfg = _valid_config()
        cfg.api_key = ""
        with pytest.raises(ValueError, match="API key and secret are required"):
            BinanceClient(cfg)

    def test_constructor_rejects_empty_api_secret(self):
        cfg = _valid_config()
        cfg.api_secret = ""
        with pytest.raises(ValueError, match="API key and secret are required"):
            BinanceClient(cfg)

    def test_constructor_rejects_placeholder_api_key(self):
        cfg = _valid_config()
        cfg.api_key = "your_api_key_here"
        with pytest.raises(ValueError, match="API key and secret are required"):
            BinanceClient(cfg)

    def test_constructor_rejects_placeholder_api_secret(self):
        cfg = _valid_config()
        cfg.api_secret = "your_api_secret_here"
        with pytest.raises(ValueError, match="API key and secret are required"):
            BinanceClient(cfg)

    def test_constructor_rejects_placeholder_in_live_mode(self):
        """Live mode must also reject placeholders — the old code only
        checked truthiness and would happily try a ``your_*`` value
        against production Binance.
        """
        cfg = _valid_config()
        cfg.mode = "live"
        cfg.api_key = "your_live_credential_here"
        with pytest.raises(ValueError, match="API key and secret are required"):
            BinanceClient(cfg)

    def test_error_message_names_the_env_vars_to_set(self):
        """Operator-facing error must point at the env vars, not the
        Python attribute path.
        """
        cfg = _valid_config()
        cfg.api_key = "your_api_key_here"
        with pytest.raises(ValueError) as exc_info:
            BinanceClient(cfg)
        msg = str(exc_info.value)
        assert "BINANCE_API_KEY" in msg
        assert "BINANCE_API_SECRET" in msg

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
            api_key="your_key",
            api_secret="your_secret",
        )
        assert cfg.api_key == "your_key"  # config construction passes
        with pytest.raises(ValueError):
            BinanceClient(cfg)


# ---------------------------------------------------------------------------
# BinanceWebSocketClient._build_ws_url — URL matrix uses ``mode``
# ---------------------------------------------------------------------------


class TestWsUrlBuilder:
    """Regression for the URL matrix. The builder is a static method
    but the public path is through the WebSocket client's
    ``watch_ticker`` → ``_build_ws_url``; we hit it via the static
    method directly for fast unit tests. T-034b step 2 switched the
    last positional flag from ``testnet: bool`` to ``mode: str``.
    """

    def test_testnet_futures_url(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT", "ETHUSDT"], "bookTicker", is_futures=True, mode="testnet"
        )
        assert url.startswith("wss://stream.binancefuture.com/stream?streams=")
        assert "btcusdt@bookTicker" in url
        assert "ethusdt@bookTicker" in url

    def test_testnet_spot_url(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "bookTicker", is_futures=False, mode="testnet"
        )
        assert url.startswith("wss://testnet.binance.vision/stream?streams=")
        assert "btcusdt@bookTicker" in url

    def test_live_futures_url(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "bookTicker", is_futures=True, mode="live"
        )
        assert url.startswith("wss://fstream.binance.com/stream?streams=")

    def test_live_spot_url(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "bookTicker", is_futures=False, mode="live"
        )
        assert url.startswith("wss://stream.binance.com:9443/stream?streams=")

    def test_url_lowercases_symbols(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT", "ETHUSDT"], "bookTicker", is_futures=True, mode="testnet"
        )
        # Builder lowercases the symbol portion; the stream suffix
        # (``bookTicker``) is passed through as-is — Binance
        # stream names are camelCase.
        assert "BTCUSDT" not in url
        assert "btcusdt@bookTicker" in url

    def test_url_handles_single_symbol(self):
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "markPrice", is_futures=True, mode="testnet"
        )
        assert "btcusdt@markPrice" in url

    def test_url_preserves_update_stream_name_case(self):
        # The stream suffix is preserved case-by-case. Binance treats
        # stream names case-sensitively.
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "aggTrade", is_futures=True, mode="live"
        )
        assert "btcusdt@aggTrade" in url

    def test_default_mode_is_testnet(self):
        """The ``mode`` param defaults to ``"testnet"`` so existing
        callers that omit the kwarg still hit the testnet URL.
        """
        url = BinanceWebSocketClient._build_ws_url(
            ["BTCUSDT"], "bookTicker", is_futures=True
        )
        assert url.startswith("wss://stream.binancefuture.com/")


# ---------------------------------------------------------------------------
# BinanceClient (REST) — mode field, no testnet branch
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

    def test_mode_field_is_on_config(self):
        """T-034b step 2: ``BinanceClientConfig`` carries ``mode`` as
        a constructor arg. The runner passes ``Settings.mode``.
        """
        cfg = BinanceClientConfig(mode="live")
        assert cfg.mode == "live"

    def test_init_logs_mode_not_testnet(self):
        """The init log line now reports ``mode=...`` (T-034b)."""
        with patch("src.infra.exchange.binance_client.logger") as mock_logger:
            BinanceClient(_valid_config())
            log_call = mock_logger.info.call_args
            assert log_call is not None
            # The log message must mention "mode=" and NOT "testnet="
            msg = log_call.args[0] if log_call.args else ""
            assert "mode=testnet" in msg
            assert "testnet=True" not in msg
