"""Unit tests for IBKR basket scanner_liquid universe (ADR-024)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from src.basket_discovery.models import BasketDiscoveryConfig
from src.basket_discovery.universe.builders import build_ibkr_futures_liquid_pool
from src.infra.exchange.ibkr_scanner import ScannedRoot


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scanner_liquid_builds_pool_from_scanner_roots():
    client = AsyncMock()

    async def _ticker(symbol: str) -> dict:
        weights = {"ES": 100.0, "NQ": 200.0, "CL": 50.0}
        w = weights.get(symbol, 1.0)
        return {
            "bid_price": w,
            "ask_price": w,
            "bid_qty": 1.0,
            "ask_qty": 1.0,
        }

    client.fetch_book_ticker.side_effect = _ticker
    scanned = [
        ScannedRoot("ES", "CME", "USD", rank=0, scanner_weight=900.0),
        ScannedRoot("NQ", "CME", "USD", rank=1, scanner_weight=800.0),
        ScannedRoot("CL", "NYMEX", "USD", rank=2, scanner_weight=700.0),
    ]

    with patch(
        "src.basket_discovery.universe.ibkr_roots.resolve_ibkr_futures_roots",
        AsyncMock(return_value=scanned),
    ):
        cfg = BasketDiscoveryConfig(
            universe="scanner_liquid",
            liquid_pool_size=2,
            semaphore_limit=2,
        )
        pool = await build_ibkr_futures_liquid_pool(client, cfg)

    assert len(pool) == 2
    assert pool[0].symbol == "ES"
