"""Unit tests for the top-level ``Settings.mode`` field.

T-034b step 1 (see ``docs/todo.md``): the per-image mode is a top-level
``Settings`` field that defaults to ``"testnet"`` and accepts only the
literal values ``"testnet"`` or ``"live"`` (rejected at construction
otherwise). Bound from the ``MODE`` env var (no ``env_prefix`` on
``Settings``; the class only configures
``env_nested_delimiter = "__"`` for sub-field binding).
"""

import pytest
from pydantic import ValidationError

from src.utils.config import Settings


class TestSettingsMode:
    def test_default_is_testnet(self, monkeypatch):
        monkeypatch.delenv("MODE", raising=False)
        settings = Settings()
        assert settings.mode == "testnet"

    def test_env_var_binds_to_testnet(self, monkeypatch):
        monkeypatch.setenv("MODE", "testnet")
        settings = Settings()
        assert settings.mode == "testnet"

    def test_env_var_binds_to_live(self, monkeypatch):
        monkeypatch.setenv("MODE", "live")
        settings = Settings()
        assert settings.mode == "live"

    def test_invalid_env_value_raises_validation_error(self, monkeypatch):
        monkeypatch.setenv("MODE", "staging")
        with pytest.raises(ValidationError):
            Settings()

    def test_explicit_constructor_arg_overrides_default(self):
        settings = Settings(mode="live")
        assert settings.mode == "live"


class TestBinanceModeUnification:
    """T-035: ``Settings.binance.mode`` is unified with ``Settings.mode``.

    The binance client reads ``self.config.mode`` to select the
    testnet vs mainnet endpoint; the mode is a deployment-time
    concept (testnet / live) carried by the per-image env file's
    ``MODE`` env var (``Settings.mode``). The risk was that
    ``Settings.binance.mode`` (bound from the ``BINANCE_MODE`` env
    var or a stray ``binance.mode`` field in the simulation YAML)
    could drift from ``Settings.mode`` and connect the runner to
    the wrong exchange silently.

    The ``_unify_binance_mode`` model validator (in
    ``src/utils/config.py``) overrides ``Settings.binance.mode``
    to match ``Settings.mode`` regardless of what the YAML or a
    stray ``BINANCE_MODE`` env var would say. The binance client
    reads ``self.config.mode`` and gets the right endpoint.

    See ADR-012 § D1 for the binding decision.
    """

    def test_BINANCE_MODE_env_var_is_overridden_by_MODE_env_var(
        self, monkeypatch
    ):
        """A stray ``BINANCE_MODE=live`` env var must NOT override
        the per-image ``MODE=testnet`` env var.
        """
        monkeypatch.setenv("MODE", "testnet")
        monkeypatch.setenv("BINANCE_MODE", "live")
        settings = Settings()
        assert settings.mode == "testnet"
        assert settings.binance.mode == "testnet", (
            "BINANCE_MODE env var must be overridden by the per-image "
            "MODE env var (the source of truth). The T-035 unification "
            "model validator ensures Settings.binance.mode follows "
            "Settings.mode. If this assertion fails, the validator is "
            "broken or removed."
        )

    def test_YAML_binance_mode_is_overridden_by_MODE_env_var(
        self, monkeypatch
    ):
        """A stray ``binance.mode: live`` field in the simulation YAML
        must NOT override the per-image ``MODE=testnet`` env var.

        Constructed via ``Settings.from_yaml(...)`` to exercise the
        YAML merge path.
        """
        from pathlib import Path

        monkeypatch.setenv("MODE", "testnet")
        yaml_content = """
mode: testnet
binance:
  mode: live
  api_key: k
  api_secret: s
"""
        yaml_path = Path("/tmp/test_unify_yaml.yaml")
        yaml_path.write_text(yaml_content)
        try:
            settings = Settings.from_yaml(yaml_path)
            assert settings.mode == "testnet"
            assert settings.binance.mode == "testnet", (
                "YAML binance.mode field must be overridden by the "
                "per-image MODE env var. The T-035 unification model "
                "validator ensures Settings.binance.mode follows "
                "Settings.mode."
            )
        finally:
            yaml_path.unlink()

    def test_unification_is_idempotent(self, monkeypatch):
        """Repeated construction with the same inputs keeps the same
        unified value (no flip-flop, no race).
        """
        monkeypatch.setenv("MODE", "live")
        for _ in range(3):
            settings = Settings()
            assert settings.mode == "live"
            assert settings.binance.mode == "live"
