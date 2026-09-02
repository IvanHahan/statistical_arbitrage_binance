"""Unit tests for IBKR front-month contract selection."""

from types import SimpleNamespace

import pytest

from src.infra.exchange.ibkr_contract_resolve import pick_front_month_contract


def _fut(symbol: str, expiry: str) -> SimpleNamespace:
    return SimpleNamespace(
        secType="FUT",
        symbol=symbol,
        lastTradeDateOrContractMonth=expiry,
    )


def test_pick_front_month_contract_chooses_nearest_active():
    contracts = [
        _fut("ES", "20261218"),
        _fut("ES", "20260919"),
        _fut("ES", "20260320"),
    ]
    picked = pick_front_month_contract(contracts)
    assert picked.lastTradeDateOrContractMonth in {"20260919", "20261218"}


def test_pick_front_month_contract_requires_contracts():
    with pytest.raises(ValueError, match="No contracts"):
        pick_front_month_contract([])
