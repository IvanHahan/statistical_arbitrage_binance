"""Unit tests for IBKR futures agent screener (ADR-023)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.agent_pipeline.screener_ibkr_futures import build_quant_shortlist_ibkr_futures
from src.strategies.agent_strategy import AgentStrategyConfig


@pytest.fixture
def ibkr_client():
    client = MagicMock()
    client.fetch_book_ticker = AsyncMock(
        return_value={
            "bid_price": 5000.0,
            "ask_price": 5001.0,
            "bid_qty": 10.0,
            "ask_qty": 12.0,
        }
    )
    return client


@pytest.mark.asyncio
async def test_ibkr_futures_shortlist_maps_roots_to_yahoo_f(ibkr_client):
    cfg = AgentStrategyConfig(
        profile="futures_ibkr",
        quant_shortlist=3,
        shortlist_pool_size=5,
        sample_method="top_n",
        universe=["ES", "NQ", "CL"],
    )
    out = await build_quant_shortlist_ibkr_futures(
        cfg,
        exchange_client=ibkr_client,
        held_symbols=set(),
        strategy_name="agent_ibkr",
    )
    assert len(out) == 3
    yahoo = {c.yahoo_ticker for c in out}
    assert "ES=F" in yahoo
    exec_syms = {c.execution_symbol for c in out}
    assert exec_syms <= {"ES", "NQ", "CL"}


@pytest.mark.asyncio
async def test_ibkr_futures_excludes_held_roots(ibkr_client):
    cfg = AgentStrategyConfig(
        profile="futures_ibkr",
        quant_shortlist=5,
        shortlist_pool_size=5,
        sample_method="top_n",
        universe=["ES", "NQ"],
    )
    out = await build_quant_shortlist_ibkr_futures(
        cfg,
        exchange_client=ibkr_client,
        held_symbols={"ES"},
        strategy_name="agent_ibkr",
    )
    assert all(c.execution_symbol != "ES" for c in out)
