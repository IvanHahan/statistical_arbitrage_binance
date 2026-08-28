"""Unit tests for agent quant screener (ADR-020 funnel stage 1)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.agent_pipeline import screener as screener_mod
from src.agent_pipeline.screener import (
    build_quant_shortlist_crypto,
    build_quant_shortlist_equity,
    held_binance_symbols,
)
from src.domain import Position, PositionLeg, Ticker24h
from src.strategies.agent_strategy import AgentStrategyConfig


def _ticker(
    symbol: str,
    *,
    quote_volume: float,
    price_change_percent: float,
) -> Ticker24h:
    return Ticker24h(
        symbol=symbol,
        open_time=0,
        open_price=1.0,
        high_price=1.0,
        low_price=1.0,
        last_price=1.0,
        volume=1.0,
        close_time=0,
        quote_volume=quote_volume,
        count=1,
        taker_buy_volume=0.0,
        taker_buy_quote_volume=0.0,
        price_change=0.0,
        price_change_percent=price_change_percent,
        weighted_avg_price=1.0,
        first_id=0,
        last_id=0,
    )


@pytest.mark.unit
def test_held_binance_symbols():
    pos = Position(
        strategy_type="agent_crypto",
        status="OPEN",
        legs=[
            PositionLeg(
                symbol="BTCUSDT",
                side="LONG",
                entry_price=1.0,
                expected_entry_price=1.0,
                quantity=1.0,
            )
        ],
    )
    assert held_binance_symbols([pos]) == {"BTCUSDT"}


@pytest.mark.asyncio
@pytest.mark.unit
async def test_crypto_quant_filters_volume_change_and_held():
    cfg = AgentStrategyConfig(
        profile="crypto_binance",
        quant_shortlist=2,
        min_quote_volume_usd=1_000_000,
        max_abs_change_pct=20,
        exclude_open_symbols=True,
    )
    client = MagicMock()
    client.get_exchange_info = AsyncMock(
        return_value=MagicMock(
            symbols=[
                MagicMock(symbol="SOLUSDT", status="TRADING"),
                MagicMock(symbol="BTCUSDT", status="TRADING"),
            ]
        )
    )
    client.fetch_all_tickers = AsyncMock(
        return_value=[
            _ticker("SOLUSDT", quote_volume=10_000_000, price_change_percent=5),
            _ticker("LOWVOLUSDT", quote_volume=100, price_change_percent=1),
            _ticker("PUMPUSDT", quote_volume=9_000_000, price_change_percent=50),
            _ticker("BTCUSDT", quote_volume=8_000_000, price_change_percent=3),
        ]
    )
    out = await build_quant_shortlist_crypto(
        cfg,
        exchange_client=client,
        held_symbols={"BTCUSDT"},
    )
    assert [c.binance_symbol for c in out] == ["SOLUSDT"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_equity_quant_requires_symbol_map_and_excludes_held(monkeypatch):
    cfg = AgentStrategyConfig(
        profile="equity_yahoo",
        universe=["AAPL", "MSFT", "NVDA"],
        symbol_map={"AAPL": "AAPLUSDT", "MSFT": "MSFTUSDT"},
        quant_shortlist=5,
        exclude_open_symbols=True,
    )

    def fake_metrics(yahoo: str) -> tuple[float, float]:
        return {"AAPL": (1e6, 1.0), "MSFT": (2e6, -0.5)}.get(yahoo, (0.0, 0.0))

    monkeypatch.setattr(screener_mod, "_fetch_yahoo_quote_metrics", fake_metrics)
    out = await build_quant_shortlist_equity(cfg, held_symbols={"MSFTUSDT"})
    assert len(out) == 1
    assert out[0].yahoo_ticker == "AAPL"
