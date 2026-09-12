"""Unit tests for Finviz → IBKR equity_ibkr path (ADR-027)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from src.agent_pipeline.finviz_screener import (
    FinvizRow,
    build_finviz_filters,
    parse_finviz_dataframe,
)
from src.agent_pipeline.schemas import AgentCandidate
from src.agent_pipeline.screener_ibkr_equity import (
    _hybrid_rank_finviz_rows,
    build_quant_shortlist_ibkr_equity,
)
from src.infra.exchange.ibkr_contracts import (
    clear_scan_root_map_for_tests,
    is_registered_stock,
)
from src.strategies.agent_strategy import AgentStrategyConfig


@pytest.fixture(autouse=True)
def _reset_contracts():
    clear_scan_root_map_for_tests()
    yield
    clear_scan_root_map_for_tests()


def test_build_finviz_filters_maps_pe_pb_buckets():
    filters = build_finviz_filters(
        max_trailing_pe=25,
        max_price_to_book=4.0,
        min_market_cap_usd=300_000_000,
    )
    assert filters["Country"] == "USA"
    assert filters["Average Volume"] == "Over 100K"
    assert filters["P/E"] == "Under 25"
    assert filters["P/B"] == "Under 4"
    assert filters["Market Cap."] == "+Small (over $300mln)"


def test_build_finviz_filters_pe_rounds_down_to_bucket():
    filters = build_finviz_filters(max_trailing_pe=27)
    assert filters["P/E"] == "Under 25"


def test_parse_finviz_dataframe_extracts_metrics():
    df = pd.DataFrame(
        [
            {
                "Ticker": "AAPL",
                "P/E": 22.5,
                "P/B": 3.1,
                "Volume": 1_500_000,
                "Market Cap": "2.5B",
            },
            {
                "Ticker": "MSFT",
                "P/E": 18.0,
                "Volume": "2M",
                "Market Cap": 1e12,
            },
        ]
    )
    rows = parse_finviz_dataframe(df, max_rows=10)
    assert len(rows) == 2
    assert rows[0].symbol == "AAPL"
    assert rows[0].pe == 22.5
    assert rows[0].pb == 3.1
    assert rows[0].volume == 1_500_000
    assert rows[0].market_cap == 2.5e9
    assert rows[1].volume == 2e6


@pytest.mark.asyncio
async def test_hybrid_rank_prefers_lower_pe():
    rows = [
        FinvizRow("CHEAP", pe=8.0, pb=1.0, volume=1e6),
        FinvizRow("EXPENSIVE", pe=40.0, pb=8.0, volume=1e6),
    ]
    config = AgentStrategyConfig(
        profile="equity_ibkr",
        hybrid_liquidity_weight=0.2,
        hybrid_value_weight=0.8,
    )
    out = await _hybrid_rank_finviz_rows(rows, config=config, pool_cap=10)
    assert [c.yahoo_ticker for c in out] == ["CHEAP", "EXPENSIVE"]
    assert out[0].score > out[1].score


def test_normalize_ibkr_stock_symbol_share_class():
    from src.infra.exchange.ibkr_contracts import (
        ibkr_stock_symbol_variants,
        normalize_ibkr_stock_symbol,
    )

    assert normalize_ibkr_stock_symbol("BRK-B") == "BRK B"
    assert normalize_ibkr_stock_symbol("bf-b") == "BF B"
    assert normalize_ibkr_stock_symbol("BRK.B") == "BRK B"
    assert normalize_ibkr_stock_symbol("AAPL") == "AAPL"
    variants = ibkr_stock_symbol_variants("BRK-B")
    assert variants[0] == "BRK B"
    assert "BRK.B" in variants


@pytest.mark.asyncio
async def test_build_quant_shortlist_finviz_then_qualify():
    config = AgentStrategyConfig(
        profile="equity_ibkr",
        finviz_max_rows=50,
        shortlist_pool_size=10,
        quant_shortlist=5,
        sample_method="top_n",
    )
    client = MagicMock()
    client.qualify_stock_symbols = AsyncMock(
        return_value={"AAPL": "AAPL", "MSFT": "MSFT", "BRK-B": "BRK B"}
    )

    finviz_rows = [
        FinvizRow("AAPL", pe=20.0, pb=3.0, volume=5e6),
        FinvizRow("MSFT", pe=22.0, pb=3.5, volume=4e6),
        FinvizRow("BRK-B", pe=15.0, pb=1.5, volume=2e6),
        FinvizRow("BAD", pe=10.0, pb=1.0, volume=3e6),
    ]

    with patch(
        "src.agent_pipeline.screener_ibkr_equity.fetch_finviz_screener_rows",
        return_value=finviz_rows,
    ):
        out = await build_quant_shortlist_ibkr_equity(
            config,
            exchange_client=client,
            held_symbols=set(),
            strategy_name="agent_ibkr_value",
        )

    client.qualify_stock_symbols.assert_awaited_once()
    exec_syms = {c.execution_symbol for c in out}
    assert "BAD" not in exec_syms
    assert exec_syms <= {"AAPL", "MSFT", "BRK B"}
    brk = next(c for c in out if c.yahoo_ticker == "BRK-B")
    assert brk.execution_symbol == "BRK B"
    assert all(c.extras.get("universe") == "finviz" for c in out)


@pytest.mark.asyncio
async def test_build_quant_shortlist_dispatches_equity_ibkr():
    from src.agent_pipeline.screener import build_quant_shortlist

    config = AgentStrategyConfig(profile="equity_ibkr")
    client = MagicMock()
    with patch(
        "src.agent_pipeline.screener_ibkr_equity.build_quant_shortlist_ibkr_equity",
        new_callable=AsyncMock,
        return_value=[
            AgentCandidate(
                yahoo_ticker="AAPL",
                execution_symbol="AAPL",
                score=1.0,
            )
        ],
    ) as mocked:
        out = await build_quant_shortlist(
            config,
            exchange_client=client,
            held_symbols=set(),
            strategy_name="agent_ibkr_value",
        )
    mocked.assert_awaited_once()
    assert out[0].execution_symbol == "AAPL"


@pytest.mark.asyncio
async def test_qualify_stock_symbols_registers_successes():
    from src.infra.exchange.ibkr_client import IBKRClient
    from src.infra.exchange.ibkr_config import IBKRClientConfig

    client = IBKRClient(IBKRClientConfig())
    client._connected = True
    client.ensure_connected = AsyncMock()
    client._ib = MagicMock()

    async def qualify(template):
        sym = getattr(template, "symbol", "")
        if sym == "AAPL":
            contract = MagicMock()
            contract.symbol = "AAPL"
            contract.conId = 265598
            return [contract]
        if sym == "BRK B":
            contract = MagicMock()
            contract.symbol = "BRK B"
            contract.conId = 12345
            return [contract]
        # Unresolved / unknown — empty or conId 0
        if sym in {"BRK-B", "ZZZZ"}:
            bad = MagicMock()
            bad.symbol = sym
            bad.conId = 0
            return [bad] if sym == "BRK-B" else []
        return []

    client._ib.qualifyContractsAsync = AsyncMock(side_effect=qualify)
    ok = await client.qualify_stock_symbols(["AAPL", "ZZZZ", "BRK-B"])
    assert ok["AAPL"] == "AAPL"
    assert ok["BRK-B"] == "BRK B"
    assert "ZZZZ" not in ok
    assert is_registered_stock("AAPL")
    assert is_registered_stock("BRK B")
