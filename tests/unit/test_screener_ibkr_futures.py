"""Unit tests for IBKR futures agent screener (ADR-023 / ADR-024)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from src.agent_pipeline.screener_ibkr_futures import build_quant_shortlist_ibkr_futures
from src.domain import Candlestick
from src.infra.exchange.ibkr_scanner import ScannedRoot
from src.strategies.agent_strategy import AgentStrategyConfig


@pytest.mark.asyncio
async def test_futures_ibkr_requires_anomaly_style():
    cfg = AgentStrategyConfig(profile="futures_ibkr", quant_style="volume")
    with pytest.raises(ValueError, match="anomaly"):
        await build_quant_shortlist_ibkr_futures(
            cfg,
            exchange_client=AsyncMock(),
            held_symbols=set(),
        )


@pytest.mark.asyncio
async def test_futures_ibkr_delegates_to_quant_screener():
    client = AsyncMock()
    client.fetch_ohlcv = AsyncMock(
        return_value=[
            Candlestick(
                open_time=float(i),
                close_time=float(i),
                open=100.0,
                high=101.0,
                low=99.0,
                close=100.5,
                volume=1000.0,
                slow_ema=0.0,
                fast_ema=0.0,
            )
            for i in range(30)
        ]
    )
    scanned = [ScannedRoot("ES", "CME", "USD", rank=0)]
    cfg = AgentStrategyConfig(
        profile="futures_ibkr",
        quant_style="anomaly",
        quant_pool_size=1,
        quant_shortlist=1,
        sample_method="top_n",
    )
    with patch(
        "src.agent_pipeline.screener_ibkr_quant.resolve_ibkr_futures_roots",
        AsyncMock(return_value=scanned),
    ):
        out = await build_quant_shortlist_ibkr_futures(
            cfg,
            exchange_client=client,
            held_symbols=set(),
        )
    assert len(out) == 1
    assert out[0].execution_symbol == "ES"
