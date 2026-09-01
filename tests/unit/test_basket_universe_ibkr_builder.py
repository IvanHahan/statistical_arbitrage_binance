"""Unit tests for IBKR futures liquid pool builder (ADR-022)."""

from unittest.mock import AsyncMock

import pytest

from src.basket_discovery.models import BasketDiscoveryConfig
from src.basket_discovery.universe.builders import build_ibkr_futures_liquid_pool


@pytest.mark.unit
@pytest.mark.asyncio
async def test_ibkr_auto_liquid_ranks_by_book_ticker():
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
    cfg = BasketDiscoveryConfig(
        universe="auto_liquid",
        liquid_pool_size=3,
        semaphore_limit=2,
    )
    pool = await build_ibkr_futures_liquid_pool(client, cfg)
    assert len(pool) == 3
    assert pool[0].symbol == "NQ"
    assert pool[0].stratum == "index"
