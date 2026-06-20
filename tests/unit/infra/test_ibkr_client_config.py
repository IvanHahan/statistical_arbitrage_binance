"""Unit tests for the IBKR client config and placeholder guard.

Mirrors the test surface of ``tests/unit/test_binance_config.py`` (T-019
/ ADR-005) for the new ``IbkrClientConfig`` introduced in T-033c:

- Direct coverage of the ``_is_placeholder_ibkr_credential`` helper.
- ``IbkrClientConfig`` defaults (paper mode on, paper gateway port).
- Env-var binding via the ``env_prefix = "ibkr_"`` +
  ``env_nested_delimiter = "__"`` convention from ADR-005 D4.
- ``username`` / ``password`` properties select the active mode's
  credentials.
"""

from src.infra.exchange.ibkr_client_config import (
    IbkrClientConfig,
    _is_placeholder_ibkr_credential,
)


# ---------------------------------------------------------------------------
# _is_placeholder_ibkr_credential — direct coverage of the guard helper
# ---------------------------------------------------------------------------


class TestIsPlaceholderIbkrCredential:
    def test_empty_string_is_placeholder(self):
        assert _is_placeholder_ibkr_credential("") is True

    def test_whitespace_only_is_not_placeholder(self):
        # The helper only flags empty / "your_*" — whitespace-only is
        # not a `your_*` prefix and will be rejected by the IB API as
        # a different error. Documented behaviour; mirrors the
        # Binance helper.
        assert _is_placeholder_ibkr_credential("   ") is False

    def test_your_prefix_lowercase_is_placeholder(self):
        assert (
            _is_placeholder_ibkr_credential("your_paper_username_here") is True
        )

    def test_your_prefix_uppercase_is_placeholder(self):
        assert _is_placeholder_ibkr_credential("YOUR_LIVE_PASSWORD") is True

    def test_your_prefix_mixed_case_is_placeholder(self):
        assert _is_placeholder_ibkr_credential("Your_Password") is True

    def test_your_prefix_with_leading_whitespace_is_placeholder(self):
        assert _is_placeholder_ibkr_credential("  your_username  ") is True

    def test_real_credential_is_not_placeholder(self):
        assert (
            _is_placeholder_ibkr_credential("du1234567_real_password") is False
        )

    def test_real_value_that_contains_your_is_not_placeholder(self):
        # The check is a *prefix* match after .strip().lower(); a real
        # password that contains "your" mid-string is not flagged.
        assert _is_placeholder_ibkr_credential("notyourkey_but_real") is False

    def test_placeholder_keyword_other_than_your_is_not_placeholder(self):
        # The helper intentionally only flags `your_*`; other shapes
        # (placeholder, xxxx, <api_key>) are not flagged here.
        assert _is_placeholder_ibkr_credential("placeholder_key") is False
        assert _is_placeholder_ibkr_credential("xxxx_password") is False
        assert _is_placeholder_ibkr_credential("<password>") is False

    def test_none_input_is_placeholder(self):
        # ``if not value`` catches ``None`` (falsy) and returns True.
        # Documented behaviour: ``None`` is treated like an empty
        # string. The helper is still typed ``value: str`` (mirrors
        # the Binance helper); this test pins the runtime semantics
        # for the case where the call site accidentally passes None.
        result = _is_placeholder_ibkr_credential(None)  # type: ignore[arg-type]  # noqa: E501
        assert result is True


# ---------------------------------------------------------------------------
# IbkrClientConfig — defaults
# ---------------------------------------------------------------------------


class TestIbkrClientConfigDefaults:
    def test_default_paper_mode_is_true(self):
        cfg = IbkrClientConfig()
        assert cfg.paper is True

    def test_default_gateway_port_is_paper(self):
        cfg = IbkrClientConfig()
        # 4002 is the IB convention for paper trading
        assert cfg.gateway_port == 4002

    def test_default_credentials_are_empty(self):
        cfg = IbkrClientConfig()
        assert cfg.paper_username == ""
        assert cfg.paper_password == ""
        assert cfg.live_username == ""
        assert cfg.live_password == ""

    def test_default_client_id_is_one(self):
        cfg = IbkrClientConfig()
        assert cfg.client_id == 1

    def test_default_account_is_empty(self):
        cfg = IbkrClientConfig()
        assert cfg.account == ""

    def test_default_gateway_host_is_empty(self):
        # Must be set explicitly via env or YAML; the client cannot
        # guess the right container name.
        cfg = IbkrClientConfig()
        assert cfg.gateway_host == ""

    def test_default_nested_configs_are_present(self):
        # Rate-limit / retry / circuit-breaker blocks are reused from
        # src/infra/exchange/utils.py and should be present with
        # their default values.
        cfg = IbkrClientConfig()
        assert cfg.rate_limit_config.limit_per_minute == 2400
        assert cfg.retry_config.max_retries == 3
        assert cfg.circuit_breaker_config.failure_threshold == 5

    def test_username_property_returns_paper_username_when_paper_true(self):
        cfg = IbkrClientConfig(
            paper_username="paper_u", live_username="live_u"
        )
        assert cfg.paper is True
        assert cfg.username == "paper_u"

    def test_username_property_returns_live_username_when_paper_false(self):
        cfg = IbkrClientConfig(
            paper=False, paper_username="paper_u", live_username="live_u"
        )
        assert cfg.username == "live_u"

    def test_password_property_returns_active_mode_password(self):
        cfg_paper = IbkrClientConfig(
            paper=True, paper_password="pp", live_password="lp"
        )
        assert cfg_paper.password == "pp"
        cfg_live = IbkrClientConfig(
            paper=False, paper_password="pp", live_password="lp"
        )
        assert cfg_live.password == "lp"


# ---------------------------------------------------------------------------
# IbkrClientConfig — env-var binding (ADR-005 D4 convention)
# ---------------------------------------------------------------------------


class TestIbkrClientConfigEnvBinding:
    def test_top_level_field_binds_from_ibkr_prefix_env(self, monkeypatch):
        monkeypatch.setenv("IBKR_PAPER", "false")
        monkeypatch.setenv("IBKR_GATEWAY_HOST", "ibkr-gateway-live")
        monkeypatch.setenv("IBKR_GATEWAY_PORT", "4001")
        monkeypatch.setenv("IBKR_CLIENT_ID", "7")
        monkeypatch.setenv("IBKR_ACCOUNT", "DU9999999")
        cfg = IbkrClientConfig()
        assert cfg.paper is False
        assert cfg.gateway_host == "ibkr-gateway-live"
        assert cfg.gateway_port == 4001
        assert cfg.client_id == 7
        assert cfg.account == "DU9999999"

    def test_credential_fields_bind_from_ibkr_prefix_env(self, monkeypatch):
        monkeypatch.setenv("IBKR_PAPER_USERNAME", "paper_user")
        monkeypatch.setenv("IBKR_PAPER_PASSWORD", "paper_pass")
        monkeypatch.setenv("IBKR_LIVE_USERNAME", "live_user")
        monkeypatch.setenv("IBKR_LIVE_PASSWORD", "live_pass")
        cfg = IbkrClientConfig()
        assert cfg.paper_username == "paper_user"
        assert cfg.paper_password == "paper_pass"
        assert cfg.live_username == "live_user"
        assert cfg.live_password == "live_pass"

    def test_nested_delimiter_binds_rate_limit_knob(self, monkeypatch):
        monkeypatch.setenv("IBKR_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE", "60")
        cfg = IbkrClientConfig()
        assert cfg.rate_limit_config.limit_per_minute == 60

    def test_nested_delimiter_binds_retry_knob(self, monkeypatch):
        monkeypatch.setenv("IBKR_RETRY_CONFIG__MAX_RETRIES", "5")
        cfg = IbkrClientConfig()
        assert cfg.retry_config.max_retries == 5

    def test_nested_delimiter_binds_circuit_breaker_knob(self, monkeypatch):
        monkeypatch.setenv(
            "IBKR_CIRCUIT_BREAKER_CONFIG__FAILURE_THRESHOLD", "10"
        )
        cfg = IbkrClientConfig()
        assert cfg.circuit_breaker_config.failure_threshold == 10

    def test_legacy_ibkr_username_env_does_not_bind(self, monkeypatch):
        # Sanity: the legacy "IBKR_USERNAME" / "IBKR_PASSWORD" shape is
        # NOT recognized; only the new IBKR_{PAPER,LIVE}_{USERNAME,PASSWORD}
        # form binds. This is a clean break per ADR-005 D4 / ADR-011 D6.
        monkeypatch.setenv("IBKR_USERNAME", "legacy_user")
        monkeypatch.setenv("IBKR_PASSWORD", "legacy_pass")
        cfg = IbkrClientConfig()
        assert cfg.paper_username == ""
        assert cfg.live_username == ""
        assert cfg.paper_password == ""
        assert cfg.live_password == ""
