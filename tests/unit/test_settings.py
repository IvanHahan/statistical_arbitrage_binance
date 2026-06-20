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
