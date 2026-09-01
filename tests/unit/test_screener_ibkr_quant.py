"""Unit tests for IBKR agent quant screener (ADR-024)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from src.agent_pipeline.screener_ibkr_quant import build_quant_shortlist_ibkr_anomaly
from src.domain import Candlestick
from src.infra.exchange.ibkr_scanner import ScannedRoot
from src.strategies.agent_strategy import AgentStrategyConfig


def _daily_bars(n: int = 40) -> list[Candlestick]:
    out: list[Candlestick] = []
    for i in range(n):
        close = 100.0 + i * 0.5
        out.append(
            Candlestick(
                open_time=float(i),
                close_time=float(i),
                open=close - 0.2,
                high=close + 0.5,
                low=close - 0.5,
                close=close,
                volume=1000.0 + i * 20,
                slow_ema=0.0,
                fast_ema=0.0,
            )
        )
    return out


@pytest.mark.asyncio
async def test_quant_screener_top_k_from_scanner():
    client = AsyncMock()
    client.fetch_ohlcv = AsyncMock(return_value=_daily_bars())
    scanned = [
        ScannedRoot(sym, "CME", "USD", rank=i, scanner_weight=900 - i)
        for i, sym in enumerate(["ES", "NQ", "CL", "GC", "NG"])
    ]
    cfg = AgentStrategyConfig(
        profile="futures_ibkr",
        quant_style="anomaly",
        quant_pool_size=3,
        quant_shortlist=2,
        sample_method="top_n",
    )

    with patch(
        "src.agent_pipeline.screener_ibkr_quant.resolve_ibkr_futures_roots",
        AsyncMock(return_value=scanned),
    ):
        out = await build_quant_shortlist_ibkr_anomaly(
            cfg,
            exchange_client=client,
            held_symbols=set(),
            strategy_name="agent_ibkr",
        )

    assert len(out) == 2
    assert all(c.execution_symbol for c in out)
    assert all(c.yahoo_ticker.endswith("=F") for c in out)
