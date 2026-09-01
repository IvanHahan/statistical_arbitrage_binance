"""Unit tests for IBKR contract mapping."""

import pytest
from ib_async import ContFuture, Future

from src.infra.exchange.ibkr_contracts import build_contract, normalize_symbol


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
def test_unknown_symbol_raises():
    with pytest.raises(ValueError, match="Unknown IBKR"):
        build_contract("NOTAREAL")
