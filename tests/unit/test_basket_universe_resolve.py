"""Unit tests for resolve_discovery_universe (ADR-022)."""

from unittest.mock import AsyncMock, patch

import pytest

from src.basket_discovery.models import BasketDiscoveryConfig
from src.basket_discovery.universe.resolve import resolve_discovery_universe
from src.basket_discovery.universe.types import LiquidSymbol


@pytest.mark.unit
@pytest.mark.asyncio
async def test_explicit_list_skips_sampling():
    client = AsyncMock()
    cfg = BasketDiscoveryConfig(universe=["ES", "NQ", "CL"])
    with patch(
        "src.basket_discovery.universe.resolve.build_liquid_pool",
        AsyncMock(
            return_value=[
                LiquidSymbol("ES", 1.0, "index"),
                LiquidSymbol("NQ", 1.0, "index"),
                LiquidSymbol("CL", 1.0, "energy"),
            ]
        ),
    ):
        out = await resolve_discovery_universe(
            client,
            cfg,
            exchange="ibkr",
            strategy_name="basket_strategy_3",
        )
    assert out == ["ES", "NQ", "CL"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_top100_normalizes_sample_size():
    client = AsyncMock()
    cfg = BasketDiscoveryConfig(universe="top100")
    pool = [LiquidSymbol(f"S{i}", float(100 - i), "g") for i in range(100)]

    with patch(
        "src.basket_discovery.universe.resolve.build_liquid_pool",
        AsyncMock(return_value=pool),
    ):
        out = await resolve_discovery_universe(
            client,
            cfg,
            exchange="binance",
            strategy_name="basket_strategy_3",
        )
    assert len(out) == 100
    assert out[0] == "S0"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_exclude_symbols_applied():
    client = AsyncMock()
    cfg = BasketDiscoveryConfig(
        universe=["ES", "NQ", "CL"],
        exclude_symbols=["CL"],
    )
    with patch(
        "src.basket_discovery.universe.resolve.build_liquid_pool",
        AsyncMock(
            return_value=[
                LiquidSymbol("ES", 1.0, "index"),
                LiquidSymbol("NQ", 1.0, "index"),
                LiquidSymbol("CL", 1.0, "energy"),
            ]
        ),
    ):
        out = await resolve_discovery_universe(
            client,
            cfg,
            exchange="ibkr",
            strategy_name="test",
        )
    assert out == ["ES", "NQ"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_empty_pool_uses_fallback():
    client = AsyncMock()
    cfg = BasketDiscoveryConfig(universe="auto_liquid")
    with patch(
        "src.basket_discovery.universe.resolve.build_liquid_pool",
        AsyncMock(return_value=[]),
    ):
        out = await resolve_discovery_universe(
            client,
            cfg,
            exchange="binance",
            strategy_name="test",
            fallback_symbols=["BTCUSDT"],
        )
    assert out == ["BTCUSDT"]
