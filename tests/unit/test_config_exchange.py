"""Unit tests for ADR-019 exchange config axis (Settings.exchange / IBKR)."""

import os
from unittest.mock import patch

import pytest

from src.utils.config import Settings


@pytest.mark.unit
def test_settings_exchange_defaults_to_binance():
    with patch.dict(os.environ, {}, clear=True):
        s = Settings()
    assert s.exchange == "binance"


@pytest.mark.unit
def test_settings_exchange_from_env():
    with patch.dict(os.environ, {"EXCHANGE": "ibkr"}, clear=True):
        s = Settings()
    assert s.exchange == "ibkr"


@pytest.mark.unit
def test_ibkr_mode_follows_settings_mode():
    with patch.dict(
        os.environ,
        {"EXCHANGE": "ibkr", "MODE": "live", "IBKR_MODE": "testnet"},
        clear=True,
    ):
        s = Settings()
    assert s.mode == "live"
    assert s.ibkr.mode == "live"


@pytest.mark.unit
def test_binance_mode_still_follows_settings_mode():
    with patch.dict(
        os.environ,
        {"MODE": "live", "BINANCE_MODE": "testnet"},
        clear=True,
    ):
        s = Settings()
    assert s.binance.mode == "live"
