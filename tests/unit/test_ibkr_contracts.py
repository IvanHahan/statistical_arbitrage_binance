"""Unit tests for IBKR contract mapping."""

import pytest
from ib_async import ContFuture, Future

from src.infra.exchange.ibkr_contracts import (
    bootstrap_ibkr_root_map,
    build_contract,
    clear_scan_root_map_for_tests,
    lookup_exchange_currency,
    normalize_symbol,
)


@pytest.mark.unit
def test_normalize_symbol():
    assert normalize_symbol(" es ") == "ES"


@pytest.mark.unit
def test_build_contract_discovery():
    c = build_contract("ES", purpose="discovery")
    assert isinstance(c, ContFuture)
    assert c.symbol == "ES"
    assert c.exchange == "CME"


@pytest.mark.unit
def test_build_contract_execution():
    c = build_contract("NQ", purpose="execution")
    assert isinstance(c, Future)
    assert c.symbol == "NQ"


@pytest.mark.unit
def test_lookup_rates_roots_without_scanner():
    clear_scan_root_map_for_tests()
    assert lookup_exchange_currency("TN") == ("CBOT", "USD")
    assert lookup_exchange_currency("UB") == ("CBOT", "USD")


@pytest.mark.unit
def test_bootstrap_ibkr_root_map_registers_catalog():
    clear_scan_root_map_for_tests()
    count = bootstrap_ibkr_root_map()
    assert count > 0
    assert lookup_exchange_currency("MES") == ("CME", "USD")


@pytest.mark.unit
def test_unknown_symbol_raises():
    with pytest.raises(ValueError, match="Unknown IBKR"):
        build_contract("NOTAREAL")
