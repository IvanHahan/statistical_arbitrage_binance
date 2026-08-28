"""Quant shortlist builders for the agent screener funnel (ADR-020)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, List, Set

from src.agent_pipeline.schemas import AgentCandidate
from src.agent_pipeline.symbol_map import binance_to_yahoo, resolve_binance_symbol
from src.domain import Position, Ticker24h
from src.infra.exchange import BinanceClient
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig


def held_binance_symbols(positions: List[Position]) -> Set[str]:
    """Binance symbols from open position legs."""
    held: Set[str] = set()
    for pos in positions:
        for leg in pos.legs:
            held.add(leg.symbol.upper())
    return held


def _crypto_composite_score(ticker: Ticker24h) -> float:
    """Higher is better: liquidity with bounded momentum."""
    vol = max(ticker.quote_volume, 0.0)
    momentum = abs(ticker.price_change_percent)
    return vol * (1.0 + min(momentum, 10.0) / 100.0)


async def build_quant_shortlist_crypto(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BinanceClient,
    held_symbols: Set[str],
) -> List[AgentCandidate]:
    """Binance 24h tickers → filtered quant shortlist."""
    shortlist_n = max(1, config.quant_shortlist)
    try:
        exchange_info = await exchange_client.get_exchange_info()
        valid = {s.symbol for s in exchange_info.symbols if s.status == "TRADING"}
        tickers = await exchange_client.fetch_all_tickers()
    except Exception as exc:
        logger.warning(f"Quant screener crypto: ticker fetch failed: {exc}")
        return []

    quote = config.quote_asset.upper()
    min_vol = float(config.min_quote_volume_usd)
    max_chg = float(config.max_abs_change_pct)
    filtered: List[Ticker24h] = []
    for t in tickers:
        if not t.symbol.endswith(quote):
            continue
        if t.quote_volume <= 0 or t.last_price <= 0:
            continue
        if valid and t.symbol not in valid:
            continue
        if t.quote_volume < min_vol:
            continue
        if abs(t.price_change_percent) > max_chg:
            continue
        sym = t.symbol.upper()
        if config.exclude_open_symbols and sym in held_symbols:
            continue
        filtered.append(t)

    filtered.sort(key=_crypto_composite_score, reverse=True)
    out: List[AgentCandidate] = []
    for t in filtered[:shortlist_n]:
        yahoo = binance_to_yahoo(t.symbol)
        score = _crypto_composite_score(t)
        out.append(
            AgentCandidate(
                yahoo_ticker=yahoo,
                binance_symbol=t.symbol,
                score=score,
                reason=(
                    f"volume={t.quote_volume:.0f} "
                    f"chg={t.price_change_percent:.2f}%"
                ),
                extras={
                    "quote_volume": t.quote_volume,
                    "price_change_percent": t.price_change_percent,
                    "profile": "crypto_binance",
                },
            )
        )
    return out


def _fetch_yahoo_quote_metrics(yahoo_ticker: str) -> tuple[float, float]:
    """Sync yfinance snapshot; returns (volume, change_pct)."""
    try:
        import yfinance as yf  # type: ignore[import-untyped]
    except ImportError:
        return 0.0, 0.0
    try:
        info = yf.Ticker(yahoo_ticker).info or {}
    except Exception:
        return 0.0, 0.0
    volume = float(info.get("averageVolume") or info.get("volume") or 0)
    change_pct = float(
        info.get("regularMarketChangePercent")
        or info.get("fiftyDayAverageChangePercent")
        or 0
    )
    return volume, change_pct


async def build_quant_shortlist_equity(
    config: "AgentStrategyConfig",
    *,
    held_symbols: Set[str],
) -> List[AgentCandidate]:
    """YAML universe → tradable, not-held shortlist with optional yfinance sort."""
    universe = list(config.universe or [])
    if not universe:
        logger.warning("Quant screener equity: empty universe")
        return []

    shortlist_n = max(1, min(config.quant_shortlist, len(universe)))
    pool: List[AgentCandidate] = []
    for idx, ticker in enumerate(universe):
        yahoo = ticker.strip().upper()
        binance = resolve_binance_symbol(
            yahoo,
            symbol_map=config.symbol_map,
            default_quote=config.quote_asset,
        )
        if not binance:
            continue
        sym = binance.upper()
        if config.exclude_open_symbols and sym in held_symbols:
            continue
        pool.append(
            AgentCandidate(
                yahoo_ticker=yahoo,
                binance_symbol=binance,
                score=float(len(universe) - idx),
                reason="configured_universe",
                extras={"profile": "equity_yahoo", "universe_rank": idx},
            )
        )

    if not pool:
        return []

    async def enrich(cand: AgentCandidate) -> AgentCandidate:
        vol, chg = await asyncio.to_thread(
            _fetch_yahoo_quote_metrics, cand.yahoo_ticker
        )
        score = vol * (1.0 + min(abs(chg), 10.0) / 100.0) if vol > 0 else cand.score
        extras = dict(cand.extras)
        extras["quote_volume"] = vol
        extras["price_change_percent"] = chg
        reason = cand.reason
        if vol > 0:
            reason = f"volume={vol:.0f} chg={chg:.2f}%"
        return cand.model_copy(
            update={"score": score, "reason": reason, "extras": extras}
        )

    enriched = await asyncio.gather(*[enrich(c) for c in pool])
    ranked = sorted(enriched, key=lambda c: c.score, reverse=True)
    return list(ranked[:shortlist_n])


async def build_quant_shortlist(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BinanceClient | None,
    held_symbols: Set[str],
) -> List[AgentCandidate]:
    """Profile-specific stage-1 quant shortlist."""
    if config.profile == "crypto_binance":
        if exchange_client is None:
            logger.error("Quant screener crypto requires exchange_client")
            return []
        return await build_quant_shortlist_crypto(
            config,
            exchange_client=exchange_client,
            held_symbols=held_symbols,
        )
    return await build_quant_shortlist_equity(config, held_symbols=held_symbols)


__all__ = [
    "build_quant_shortlist",
    "build_quant_shortlist_crypto",
    "build_quant_shortlist_equity",
    "held_binance_symbols",
]
