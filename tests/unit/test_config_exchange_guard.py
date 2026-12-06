"""Guardrails: EXCHANGE must match CONFIG_PATH (ADR-019)."""

from pathlib import Path

import pytest

from src.utils.config import Settings, load_settings, validate_exchange_config


class TestValidateExchangeConfig:
    def test_ibkr_exchange_requires_ibkr_yaml(self):
        with pytest.raises(ValueError, match="not an IBKR config"):
            validate_exchange_config("ibkr", "config/binance.yaml")

    def test_binance_exchange_rejects_ibkr_yaml(self):
        with pytest.raises(ValueError, match="is an IBKR config"):
            validate_exchange_config("binance", "config/ibkr.yaml")

    def test_ibkr_exchange_accepts_ibkr_yaml(self):
        validate_exchange_config("ibkr", "config/ibkr.yaml")

    def test_binance_exchange_accepts_binance_yaml(self):
        validate_exchange_config("binance", "config/binance.yaml")


class TestIbkrYamlStrategies:
    def test_ibkr_yaml_loads_ibkr_strategies_only(self):
        settings = Settings.from_yaml(Path("config/ibkr.yaml"))
        assert set(settings.strategies.keys()) == {
            "basket_strategy_3",
            "basket_strategy_5",
            "agent_ibkr",
        }


class TestLoadSettings:
    def test_load_settings_ibkr_stack(self, monkeypatch):
        monkeypatch.setenv("CONFIG_PATH", "config/ibkr.yaml")
        monkeypatch.setenv("EXCHANGE", "ibkr")
        settings = load_settings()
        assert settings.exchange == "ibkr"
        assert "agent_ibkr" in settings.strategies
        assert "trend_strategy" not in settings.strategies

    def test_load_settings_rejects_mismatched_exchange(self, monkeypatch):
        monkeypatch.setenv("CONFIG_PATH", "config/binance.yaml")
        monkeypatch.setenv("EXCHANGE", "ibkr")
        with pytest.raises(ValueError, match="not an IBKR config"):
            load_settings()
