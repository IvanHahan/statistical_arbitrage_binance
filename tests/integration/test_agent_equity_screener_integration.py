"""Live integration: equity quant shortlist (volume + hybrid).

TradFi EQUITY perpetuals live on Binance USD-M **mainnet**, not futures
testnet — this module uses ``mode=live`` for public market data only.

Prerequisites:
- ``BINANCE_API_KEY`` / ``BINANCE_API_SECRET`` (loaded from ``.env`` /
  ``.env.binance-live`` or legacy ``.env.live``)
- Network access to Binance + Yahoo (hybrid)

Run::

    pytest tests/integration/test_agent_equity_screener_integration.py -v -s

Skip::

    pytest -m "not integration"
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import pytest_asyncio
from dotenv import load_dotenv

from src.agent_pipeline.screener import build_quant_shortlist_equity
from src.infra.exchange import BinanceClient
from src.infra.exchange.binance_client import BinanceRestClientConfig
from src.infra.exchange.utils import CircuitBreakerConfig, RateLimitConfig, RetryConfig
from src.strategies.agent_strategy import AgentStrategyConfig

pytestmark = [pytest.mark.integration, pytest.mark.slow]

_ROOT = Path(__file__).resolve().parents[2]
# Prefer live env when present (same keys the app-live container uses).
for _env_name in (".env.binance-live", ".env.live", ".env"):
    load_dotenv(_ROOT / _env_name, override=False)

_API_KEY = os.getenv("BINANCE_API_KEY", "")
_API_SECRET = os.getenv("BINANCE_API_SECRET", "")

_DEFAULT_EXCLUDE = [
    "SOXL",
    "SOXS",
    "TQQQ",
    "SQQQ",
    "KORU",
    "SPCX",
    "MUU",
    "MVLL",
    "SNXX",
    "DRAM",
]


def _have_binance_creds() -> bool:
    return bool(_API_KEY) and bool(_API_SECRET) and "your_" not in _API_KEY.lower()


@pytest_asyncio.fixture
async def live_binance_client():
    """Mainnet futures client (public market data for TradFi equities)."""
    if not _have_binance_creds():
        pytest.skip("BINANCE_API_KEY / BINANCE_API_SECRET not set")
    client = BinanceClient(
        config=BinanceRestClientConfig(
            api_key=_API_KEY,
            api_secret=_API_SECRET,
            mode="live",
            rate_limit_config=RateLimitConfig(limit_per_minute=1200),
            retry_config=RetryConfig(max_retries=3),
            circuit_breaker_config=CircuitBreakerConfig(failure_threshold=5),
        ),
    )
    try:
        yield client
    finally:
        await client.close()


def _equity_cfg(**overrides: object) -> AgentStrategyConfig:
    base = dict(
        profile="equity_yahoo",
        quant_shortlist=10,
        min_quote_volume_usd=5_000_000,
        max_abs_change_pct=25,
        exclude_open_symbols=True,
        exclude_bases=list(_DEFAULT_EXCLUDE),
        quant_style="volume",
        hybrid_liquidity_weight=0.5,
        hybrid_value_weight=0.5,
    )
    base.update(overrides)
    return AgentStrategyConfig(**base)  # type: ignore[arg-type]


def _print_candidates(title: str, cands: list) -> None:
    print(f"\n=== {title} ({len(cands)}) ===")
    print(
        f"{'#':>2}  {'yahoo':8} {'binance':14} {'score':>10}  "
        f"{'vol':>12}  pe/pb / extras"
    )
    for i, c in enumerate(cands, 1):
        vol = c.extras.get("quote_volume")
        pe = c.extras.get("pe")
        pb = c.extras.get("pb")
        liq = c.extras.get("liq_pct")
        val = c.extras.get("value_pct")
        extra = ""
        if liq is not None:
            extra = (
                f"liq={liq:.2f} val={val:.2f} "
                f"pe={pe} pb={pb}"
            )
        else:
            extra = f"chg={c.extras.get('price_change_percent')}"
        vol_s = f"{vol:,.0f}" if isinstance(vol, (int, float)) else "-"
        print(
            f"{i:2d}  {c.yahoo_ticker:8} {c.binance_symbol or '-':14} "
            f"{c.score:10.4f}  {vol_s:>12}  {extra}"
        )


@pytest.mark.asyncio
async def test_equity_volume_shortlist_live(live_binance_client):
    """Volume-only shortlist from live TradFi EQUITY perps."""
    cfg = _equity_cfg(quant_style="volume", quant_shortlist=10)
    out = await build_quant_shortlist_equity(
        cfg,
        exchange_client=live_binance_client,
        held_symbols=set(),
    )
    _print_candidates("equity volume shortlist", out)

    assert out, "expected at least one EQUITY USDT perp after filters"
    assert len(out) <= 10
    excluded = {b.upper() for b in _DEFAULT_EXCLUDE}
    for c in out:
        assert c.binance_symbol and c.binance_symbol.endswith("USDT")
        assert c.yahoo_ticker
        assert c.yahoo_ticker not in excluded
        assert c.extras.get("profile") == "equity_yahoo"
        assert c.extras.get("quant_style") == "volume"


@pytest.mark.asyncio
async def test_equity_hybrid_shortlist_live(live_binance_client):
    """Hybrid shortlist: Binance liquidity + Yahoo PE/PB (slower)."""
    cfg = _equity_cfg(quant_style="hybrid", quant_shortlist=10)
    out = await build_quant_shortlist_equity(
        cfg,
        exchange_client=live_binance_client,
        held_symbols=set(),
    )
    _print_candidates("equity hybrid shortlist", out)

    assert out, "expected at least one hybrid equity candidate"
    assert len(out) <= 10
    excluded = {b.upper() for b in _DEFAULT_EXCLUDE}
    for c in out:
        assert c.yahoo_ticker not in excluded
        assert c.extras.get("quant_style") == "hybrid"
        assert "liq_pct" in c.extras
        assert "value_pct" in c.extras
