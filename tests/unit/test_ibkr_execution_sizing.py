"""Unit tests for IBKR execution quote_qty → contract sizing (ADR-023)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.domain import Order
from src.execution.base import ExecutionConfig
from src.execution.ibkr import IBKRExecutionEngine


@pytest.fixture
def engine():
    client = MagicMock()
    client.fetch_book_ticker = AsyncMock(
        return_value={"bid_price": 5000.0, "ask_price": 5001.0}
    )
    config = ExecutionConfig(
        execution_mode="exchange",
        client_type="futures",
        leverage_ratio=None,
        margin_mode=None,
    )
    return IBKRExecutionEngine(client=client, config=config)


@pytest.mark.asyncio
async def test_calibrate_order_converts_quote_qty_to_contracts(engine):
    order = Order(
        symbol="ES",
        side="BUY",
        quote_qty=300_000.0,
        order_type="market",
        market="futures",
    )
    calibrated = await engine._calibrate_order(order)
    # ES notional ≈ 5000.5 × 50 = 250025 → floor(300000/250025) = 1
    assert calibrated.qty == 1


@pytest.mark.asyncio
async def test_calibrate_order_preserves_explicit_qty(engine):
    order = Order(
        symbol="ES",
        side="BUY",
        qty=2.0,
        order_type="market",
        market="futures",
    )
    calibrated = await engine._calibrate_order(order)
    assert calibrated.qty == 2
