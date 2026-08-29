"""Unit tests for agent quant screener (ADR-020 funnel stage 1)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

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


def _ex_sym(
    symbol: str,
    *,
    status: str = "TRADING",
    base_asset: str | None = None,
    quote_asset: str = "USDT",
    underlying_type: str | None = "COIN",
    contract_type: str | None = "PERPETUAL",
) -> MagicMock:
    base = base_asset or symbol.replace("USDT", "")
    return MagicMock(
        symbol=symbol,
        status=status,
        base_asset=base,
        quote_asset=quote_asset,
        underlying_type=underlying_type,
        contract_type=contract_type,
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
                _ex_sym("SOLUSDT"),
                _ex_sym("BTCUSDT"),
                _ex_sym("LOWVOLUSDT"),
                _ex_sym("PUMPUSDT"),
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
async def test_crypto_quant_excludes_tradifi_perpetuals():
    cfg = AgentStrategyConfig(
        profile="crypto_binance",
        quant_shortlist=5,
        min_quote_volume_usd=1_000_000,
        max_abs_change_pct=50,
        exclude_open_symbols=True,
    )
    client = MagicMock()
    client.get_exchange_info = AsyncMock(
        return_value=MagicMock(
            symbols=[
                _ex_sym("SOLUSDT"),
                _ex_sym(
                    "SNDKUSDT",
                    underlying_type="EQUITY",
                    contract_type="TRADIFI_PERPETUAL",
                ),
            ]
        )
    )
    client.fetch_all_tickers = AsyncMock(
        return_value=[
            _ticker("SNDKUSDT", quote_volume=99_000_000, price_change_percent=2),
            _ticker("SOLUSDT", quote_volume=10_000_000, price_change_percent=5),
        ]
    )
    out = await build_quant_shortlist_crypto(
        cfg,
        exchange_client=client,
        held_symbols=set(),
    )
    assert [c.binance_symbol for c in out] == ["SOLUSDT"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_equity_quant_discovers_equity_perps_and_excludes_held():
    cfg = AgentStrategyConfig(
        profile="equity_yahoo",
        quant_shortlist=5,
        min_quote_volume_usd=1_000_000,
        max_abs_change_pct=25,
        exclude_open_symbols=True,
    )
    client = MagicMock()
    client.get_exchange_info = AsyncMock(
        return_value=MagicMock(
            symbols=[
                _ex_sym("BTCUSDT"),
                _ex_sym(
                    "AAPLUSDT",
                    underlying_type="EQUITY",
                    contract_type="TRADIFI_PERPETUAL",
                ),
                _ex_sym(
                    "NVDAUSDT",
                    underlying_type="EQUITY",
                    contract_type="TRADIFI_PERPETUAL",
                ),
                _ex_sym(
                    "MSFTUSDT",
                    underlying_type="EQUITY",
                    contract_type="TRADIFI_PERPETUAL",
                ),
                _ex_sym(
                    "SKHYNIXUSDT",
                    base_asset="SKHYNIX",
                    underlying_type="KR_EQUITY",
                    contract_type="TRADIFI_PERPETUAL",
                ),
            ]
        )
    )
    client.fetch_all_tickers = AsyncMock(
        return_value=[
            _ticker("BTCUSDT", quote_volume=50_000_000, price_change_percent=1),
            _ticker("NVDAUSDT", quote_volume=20_000_000, price_change_percent=3),
            _ticker("AAPLUSDT", quote_volume=15_000_000, price_change_percent=2),
            _ticker("MSFTUSDT", quote_volume=12_000_000, price_change_percent=1),
            _ticker("SKHYNIXUSDT", quote_volume=40_000_000, price_change_percent=4),
        ]
    )
    out = await build_quant_shortlist_equity(
        cfg,
        exchange_client=client,
        held_symbols={"MSFTUSDT"},
    )
    assert [c.binance_symbol for c in out] == ["NVDAUSDT", "AAPLUSDT"]
    assert [c.yahoo_ticker for c in out] == ["NVDA", "AAPL"]
