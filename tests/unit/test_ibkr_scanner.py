"""Unit tests for IBKR Market Scanner (ADR-024)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.infra.exchange.ibkr_contracts import clear_scan_root_map_for_tests
from src.infra.exchange.ibkr_scanner import (
    ScannedRoot,
    _parse_scan_data,
    clear_scanner_cache_for_tests,
    dedupe_scan_hits_to_roots,
    resolve_ibkr_futures_roots,
    scan_futures_roots_from_ib,
)


@pytest.fixture(autouse=True)
def _reset_scan_state():
    clear_scanner_cache_for_tests()
    clear_scan_root_map_for_tests()
    yield
    clear_scanner_cache_for_tests()
    clear_scan_root_map_for_tests()


def _scan_row(symbol: str, rank: int, exchange: str = "CME") -> SimpleNamespace:
    contract = SimpleNamespace(
        secType="FUT",
        symbol=symbol,
        exchange=exchange,
        currency="USD",
    )
    details = SimpleNamespace(contract=contract)
    return SimpleNamespace(rank=rank, contractDetails=details)


def test_dedupe_scan_hits_keeps_best_rank_per_root():
    hits = [
        ScannedRoot("ES", "CME", "USD", rank=5),
        ScannedRoot("ES", "CME", "USD", rank=1),
        ScannedRoot("NQ", "CME", "USD", rank=2),
    ]
    out = dedupe_scan_hits_to_roots(hits)
    assert [h.symbol for h in out] == ["ES", "NQ"]
    assert out[0].rank == 1


@pytest.mark.asyncio
async def test_scan_futures_roots_from_ib_parses_rows():
    ib = MagicMock()
    ib.reqScannerDataAsync = AsyncMock(
        side_effect=[
            [
                _scan_row("ES", 0),
                _scan_row("ES", 3),
                _scan_row("NQ", 2),
            ],
            [],
            [],
        ]
    )
    roots = await scan_futures_roots_from_ib(
        ib,
        scan_code="MOST_ACTIVE",
        instrument="FUT.US",
        location_code="",
        max_rows=50,
    )
    symbols = {r.symbol for r in roots}
    assert "ES" in symbols
    assert "NQ" in symbols
    assert len(roots) == 2
    assert ib.reqScannerDataAsync.await_count == 2


@pytest.mark.asyncio
async def test_scan_futures_roots_single_location_skips_multi_venue():
    ib = MagicMock()
    ib.reqScannerDataAsync = AsyncMock(
        return_value=[_scan_row("CL", 0, exchange="NYMEX")]
    )
    roots = await scan_futures_roots_from_ib(
        ib,
        scan_code="MOST_ACTIVE",
        instrument="FUT.US",
        location_code="FUT.US.NYMEX",
        max_rows=50,
    )
    assert [r.symbol for r in roots] == ["CL"]
    ib.reqScannerDataAsync.assert_awaited_once()


def test_parse_scan_data_accepts_globex_alias():
    contract = SimpleNamespace(
        secType="FUT",
        symbol="ES",
        exchange="GLOBEX",
        primaryExchange="",
        currency="USD",
    )
    details = SimpleNamespace(contract=contract)
    row = SimpleNamespace(rank=0, contractDetails=details)
    parsed = _parse_scan_data(row)
    assert parsed is not None
    assert parsed.symbol == "ES"
    assert parsed.exchange == "CME"


@pytest.mark.asyncio
async def test_scan_futures_roots_excludes_coinderiv():
    ib = MagicMock()
    ib.reqScannerDataAsync = AsyncMock(
        return_value=[
            _scan_row("ES", 0, exchange="CME"),
            _scan_row("BIT", 1, exchange="COINDERIV"),
        ]
    )
    roots = await scan_futures_roots_from_ib(
        ib,
        scan_code="MOST_ACTIVE",
        instrument="FUT.US",
        location_code="FUT.US.CME",
        max_rows=50,
    )
    assert [r.symbol for r in roots] == ["ES"]


@pytest.mark.asyncio
async def test_resolve_ibkr_futures_roots_catalog_fallback(monkeypatch):
    monkeypatch.setenv("IBKR_SCANNER_FALLBACK", "catalog")
    client = MagicMock()
    client.scan_futures_roots = AsyncMock(return_value=[])
    roots = await resolve_ibkr_futures_roots(client, max_rows=100)
    assert len(roots) >= 10
    assert any(r.symbol == "ES" for r in roots)


@pytest.mark.asyncio
async def test_resolve_ibkr_futures_roots_falls_back_scan_code():
    client = MagicMock()
    client.scan_futures_roots = AsyncMock(
        side_effect=[
            [],
            [ScannedRoot("ES", "CME", "USD", rank=0, scanner_weight=999.0)],
        ]
    )
    roots = await resolve_ibkr_futures_roots(
        client,
        scan_code="HIGH_OPEN_INTEREST",
        max_rows=100,
    )
    assert len(roots) == 1
    assert roots[0].symbol == "ES"
    assert client.scan_futures_roots.await_count == 2


@pytest.mark.asyncio
async def test_resolve_ibkr_futures_roots_uses_client_scan():
    client = MagicMock()
    client.scan_futures_roots = AsyncMock(
        return_value=[
            ScannedRoot("CL", "NYMEX", "USD", rank=0, scanner_weight=999.0),
        ]
    )
    roots = await resolve_ibkr_futures_roots(client, max_rows=100)
    assert len(roots) == 1
    assert roots[0].symbol == "CL"
