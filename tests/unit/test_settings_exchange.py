"""Unit tests for the per-exchange ``Settings`` extensions (T-033c).

T-033c adds two new fields to ``src.utils.config.Settings``:

- ``Settings.ibkr: IbkrClientConfig`` — sibling of ``Settings.binance``;
  defaults to a fresh ``IbkrClientConfig()`` so legacy Binance-only
  setups keep working without changes.
- ``Settings.exchange: str`` — top-level field that binds from the
  ``EXCHANGE`` env var; the app factory in T-033d reads this to
  decide which adapter to build.

These tests pin both behaviours:

- ``Settings.exchange`` defaults to ``"binance"`` and binds from
  ``EXCHANGE``.
- ``Settings.ibkr`` is always present (default ``IbkrClientConfig()``)
  and can be overridden via env vars.
- ``Settings.from_yaml("config/binance.yaml")`` and
  ``Settings.from_yaml("config/ibkr.yaml")`` both load without error
  and surface the expected per-exchange config block.

The YAML smoke test is deliberately tolerant: it asserts the
high-level shape (``settings.binance`` is set / ``settings.ibkr`` is
set) rather than every field, so the test stays valid as the YAMLs
evolve.
"""

from pathlib import Path

import pytest

from src.utils.config import Settings


REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"


# ---------------------------------------------------------------------------
# Settings.exchange — default + env binding (T-033c; ADR-011 D4)
# ---------------------------------------------------------------------------


class TestSettingsExchangeDefault:
    def test_default_exchange_is_binance(self, monkeypatch):
        # Defensive: clear any pre-set EXCHANGE from the test env
        monkeypatch.delenv("EXCHANGE", raising=False)
        s = Settings()
        assert s.exchange == "binance"

    def test_settings_binance_block_still_present_by_default(self):
        # Regression guard: T-033c must NOT remove `Settings.binance`
        # (the legacy Binance app depends on it). See ADR-011 D6.
        s = Settings()
        assert hasattr(s, "binance")
        assert s.binance is not None

    def test_settings_ibkr_block_present_by_default(self):
        # T-033c adds `Settings.ibkr`; legacy Binance setups get an
        # empty `IbkrClientConfig()` automatically.
        s = Settings()
        assert hasattr(s, "ibkr")
        assert s.ibkr is not None


class TestSettingsExchangeEnvBinding:
    def test_exchange_binds_from_EXCHANGE_env_binance(self, monkeypatch):
        monkeypatch.setenv("EXCHANGE", "binance")
        s = Settings()
        assert s.exchange == "binance"

    def test_exchange_binds_from_EXCHANGE_env_ibkr(self, monkeypatch):
        monkeypatch.setenv("EXCHANGE", "ibkr")
        s = Settings()
        assert s.exchange == "ibkr"

    def test_exchange_accepts_arbitrary_string_for_now(self, monkeypatch):
        # T-033c only adds the binding; validation of the value
        # (e.g. raising on "kraken") is the factory's job in T-033d.
        # Until then, an unknown value is silently stored.
        monkeypatch.setenv("EXCHANGE", "future_exchange_xyz")
        s = Settings()
        assert s.exchange == "future_exchange_xyz"


# ---------------------------------------------------------------------------
# Settings.ibkr — env binding via the per-field prefix
# ---------------------------------------------------------------------------


class TestSettingsIbkrEnvBinding:
    def test_settings_ibkr_picks_up_IBKR_prefix_env_vars(self, monkeypatch):
        monkeypatch.setenv("IBKR_PAPER_USERNAME", "settings_paper_user")
        monkeypatch.setenv("IBKR_PAPER_PASSWORD", "settings_paper_pass")
        monkeypatch.setenv("IBKR_LIVE_USERNAME", "settings_live_user")
        monkeypatch.setenv("IBKR_LIVE_PASSWORD", "settings_live_pass")
        monkeypatch.setenv("IBKR_PAPER", "false")
        monkeypatch.setenv("IBKR_GATEWAY_HOST", "settings-gateway-live")
        monkeypatch.setenv("IBKR_GATEWAY_PORT", "4001")
        s = Settings()
        assert s.ibkr.paper_username == "settings_paper_user"
        assert s.ibkr.paper_password == "settings_paper_pass"
        assert s.ibkr.live_username == "settings_live_user"
        assert s.ibkr.live_password == "settings_live_pass"
        assert s.ibkr.paper is False
        assert s.ibkr.gateway_host == "settings-gateway-live"
        assert s.ibkr.gateway_port == 4001

    def test_settings_binance_still_picks_up_BINANCE_prefix_env_vars(
        self, monkeypatch
    ):
        # Regression guard: T-033c must not change the `binance` env
        # binding (ADR-005 D4). `Settings.binance` should still read
        # `BINANCE_*` env vars.
        monkeypatch.setenv("BINANCE_TESTNET_API_KEY", "settings_testnet_key")
        monkeypatch.setenv(  # noqa: E501
            "BINANCE_TESTNET_API_SECRET", "settings_testnet_secret"
        )
        monkeypatch.setenv("BINANCE_TESTNET", "false")
        s = Settings()
        assert s.binance.testnet_api_key == "settings_testnet_key"
        assert s.binance.testnet_api_secret == "settings_testnet_secret"
        assert s.binance.testnet is False


# ---------------------------------------------------------------------------
# Settings.from_yaml — both per-exchange YAMLs load (T-033c acceptance)
# ---------------------------------------------------------------------------


class TestSettingsFromYaml:
    def test_binance_yaml_loads(self):
        yaml_path = CONFIG_DIR / "binance.yaml"
        if not yaml_path.exists():
            pytest.skip("config/binance.yaml not present")
        s = Settings.from_yaml(yaml_path)
        # Binance block is set, ibkr block is the default empty config
        # (the YAML does not define an `ibkr:` block; that's by design —
        # the Binance process never touches IBKR state).
        assert s.binance is not None
        # The .from_yaml call must not raise; the result is a Settings
        # with the global config propagated per
        # `Settings.propagate_global_config`.
        assert hasattr(s, "ibkr")

    def test_ibkr_yaml_loads(self):
        yaml_path = CONFIG_DIR / "ibkr.yaml"
        if not yaml_path.exists():
            pytest.skip("config/ibkr.yaml not present")
        s = Settings.from_yaml(yaml_path)
        # IBKR block is set, binance block is the default empty config
        # (the YAML does not define a `binance:` block; that's by
        # design — the IBKR process never touches Binance state).
        assert s.ibkr is not None
        assert s.ibkr.paper is True
        assert s.ibkr.gateway_port == 4002
        assert hasattr(s, "binance")
