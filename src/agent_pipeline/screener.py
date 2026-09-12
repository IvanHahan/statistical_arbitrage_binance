"""Quant shortlist builders for the agent screener funnel (ADR-020)."""

from __future__ import annotations

import asyncio
import math
from typing import TYPE_CHECKING, Dict, List, Optional, Sequence, Set, Tuple

from src.agent_pipeline.sampling_adapter import sample_agent_candidates
from src.agent_pipeline.schemas import AgentCandidate
from src.agent_pipeline.symbol_map import binance_to_yahoo
from src.agent_pipeline.screener_ibkr_futures import build_quant_shortlist_ibkr_futures
from src.domain import ExchangeSymbol, Position, Ticker24h
from src.infra.exchange import BinanceClient
from src.infra.exchange.base import BaseExchangeClient
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig

_TRADIFI_CONTRACT = "TRADIFI_PERPETUAL"
_EQUITY_UNDERLYING = "EQUITY"


def held_binance_symbols(positions: List[Position]) -> Set[str]:
    """Binance symbols from open position legs."""
    held: Set[str] = set()
    for pos in positions:
        for leg in pos.legs:
            held.add(leg.symbol.upper())
    return held


def held_execution_symbols(positions: List[Position]) -> Set[str]:
    """Execution symbols (Binance pair or IBKR root) from open position legs."""
    return held_binance_symbols(positions)


def _crypto_composite_score(ticker: Ticker24h) -> float:
    """Higher is better: liquidity with bounded momentum."""
    vol = max(ticker.quote_volume, 0.0)
    momentum = abs(ticker.price_change_percent)
    return vol * (1.0 + min(momentum, 10.0) / 100.0)


def _trading_symbol_index(
    symbols: List[ExchangeSymbol],
) -> Dict[str, ExchangeSymbol]:
    """Map TRADING symbol → ExchangeSymbol."""
    return {
        s.symbol.upper(): s
        for s in symbols
        if s.status == "TRADING" and s.symbol
    }


def _passes_volume_filters(
    ticker: Ticker24h,
    *,
    quote: str,
    min_vol: float,
    max_chg: float,
    held_symbols: Set[str],
    exclude_open: bool,
) -> bool:
    if not ticker.symbol.endswith(quote):
        return False
    if ticker.quote_volume <= 0 or ticker.last_price <= 0:
        return False
    if ticker.quote_volume < min_vol:
        return False
    if abs(ticker.price_change_percent) > max_chg:
        return False
    sym = ticker.symbol.upper()
    if exclude_open and sym in held_symbols:
        return False
    return True


def _percentile_ranks(
    values: Sequence[float], *, higher_is_better: bool
) -> List[float]:
    """Average-rank percentiles in ``[0, 1]`` for a pool.

    Tied values share the mean of their ordinal ranks. A single-element pool
    gets ``1.0``.
    """
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [1.0]

    # Sort indices by value (ascending). For higher_is_better we want high
    # values → high percentile, so rank from low→high then scale.
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        # 1-based average rank of the tie group
        avg_rank = (i + j + 2) / 2.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1

    # Map 1..n → 0..1; for lower_is_better invert so cheap → high score.
    out: List[float] = []
    for r in ranks:
        pct = (r - 1.0) / (n - 1) if n > 1 else 1.0
        out.append(pct if higher_is_better else 1.0 - pct)
    return out


def _normalize_hybrid_weights(w_liq: float, w_val: float) -> Tuple[float, float]:
    total = float(w_liq) + float(w_val)
    if total <= 0:
        return 0.5, 0.5
    return float(w_liq) / total, float(w_val) / total


def _positive_or_none(raw: object) -> Optional[float]:
    try:
        val = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val <= 0:
        return None
    return val


def _fetch_yahoo_value_metrics(
    yahoo_ticker: str,
) -> Tuple[Optional[float], Optional[float]]:
    """Sync yfinance snapshot; returns (trailing_pe, price_to_book)."""
    pe, pb, _ = _fetch_yahoo_equity_fundamentals(yahoo_ticker)
    return pe, pb


def _fetch_yahoo_equity_fundamentals(
    yahoo_ticker: str,
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """Sync yfinance snapshot: (trailing_pe, price_to_book, market_cap)."""
    try:
        import yfinance as yf  # type: ignore[import-untyped]
    except ImportError:
        return None, None, None
    try:
        info = yf.Ticker(yahoo_ticker).info or {}
    except Exception:
        return None, None, None
    pe = _positive_or_none(info.get("trailingPE") or info.get("forwardPE"))
    pb = _positive_or_none(info.get("priceToBook"))
    mcap = _positive_or_none(info.get("marketCap"))
    return pe, pb, mcap


async def build_quant_shortlist_crypto(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BinanceClient,
    held_symbols: Set[str],
    strategy_name: str = "agent_crypto",
) -> List[AgentCandidate]:
    """Binance 24h tickers → filtered quant shortlist (crypto only)."""
    pool_cap = max(config.shortlist_pool_size, config.quant_shortlist)
    try:
        exchange_info = await exchange_client.get_exchange_info()
        by_symbol = _trading_symbol_index(exchange_info.symbols)
        # Crypto path: TRADING and not TradFi (missing contract_type = crypto-ok).
        valid = {
            sym
            for sym, meta in by_symbol.items()
            if (meta.contract_type or "").upper() != _TRADIFI_CONTRACT
        }
        tickers = await exchange_client.fetch_all_tickers()
    except Exception as exc:
        logger.warning(f"Quant screener crypto: ticker fetch failed: {exc}")
        return []

    quote = config.quote_asset.upper()
    min_vol = float(config.min_quote_volume_usd)
    max_chg = float(config.max_abs_change_pct)
    filtered: List[Ticker24h] = []
    for t in tickers:
        if t.symbol.upper() not in valid:
            continue
        if not _passes_volume_filters(
            t,
            quote=quote,
            min_vol=min_vol,
            max_chg=max_chg,
            held_symbols=held_symbols,
            exclude_open=config.exclude_open_symbols,
        ):
            continue
        filtered.append(t)

    filtered.sort(key=_crypto_composite_score, reverse=True)
    pool: List[AgentCandidate] = []
    for t in filtered[:pool_cap]:
        yahoo = binance_to_yahoo(t.symbol)
        score = _crypto_composite_score(t)
        pool.append(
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
    return sample_agent_candidates(pool, config, strategy_name=strategy_name)


def _equity_candidates_volume_sort(
    filtered: List[Tuple[Ticker24h, ExchangeSymbol]],
    *,
    pool_cap: int,
    quant_style: str,
) -> List[AgentCandidate]:
    ranked = sorted(
        filtered, key=lambda pair: _crypto_composite_score(pair[0]), reverse=True
    )
    out: List[AgentCandidate] = []
    for t, meta in ranked[:pool_cap]:
        yahoo = (meta.base_asset or "").strip().upper()
        if not yahoo:
            continue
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
                    "profile": "equity_yahoo",
                    "underlying_type": meta.underlying_type,
                    "contract_type": meta.contract_type,
                    "quant_style": quant_style,
                },
            )
        )
    return out


async def _equity_candidates_hybrid_sort(
    filtered: List[Tuple[Ticker24h, ExchangeSymbol]],
    *,
    config: "AgentStrategyConfig",
    pool_cap: int,
) -> List[AgentCandidate]:
    w_liq, w_val = _normalize_hybrid_weights(
        config.hybrid_liquidity_weight, config.hybrid_value_weight
    )
    liq_scores = [_crypto_composite_score(t) for t, _ in filtered]
    liq_pcts = _percentile_ranks(liq_scores, higher_is_better=True)

    tickers = [
        (meta.base_asset or "").strip().upper() for _, meta in filtered
    ]

    async def _one(yahoo: str) -> Tuple[Optional[float], Optional[float]]:
        if not yahoo:
            return None, None
        return await asyncio.to_thread(_fetch_yahoo_value_metrics, yahoo)

    metrics = await asyncio.gather(*[_one(y) for y in tickers])

    pe_vals: List[Optional[float]] = [m[0] for m in metrics]
    pb_vals: List[Optional[float]] = [m[1] for m in metrics]

    # Percentile only over names with a usable metric; map back by index.
    pe_idx = [i for i, v in enumerate(pe_vals) if v is not None]
    pb_idx = [i for i, v in enumerate(pb_vals) if v is not None]
    pe_pct_by_i: Dict[int, float] = {}
    pb_pct_by_i: Dict[int, float] = {}
    if pe_idx:
        pe_ranks = _percentile_ranks(
            [float(pe_vals[i]) for i in pe_idx], higher_is_better=False
        )
        pe_pct_by_i = dict(zip(pe_idx, pe_ranks))
    if pb_idx:
        pb_ranks = _percentile_ranks(
            [float(pb_vals[i]) for i in pb_idx], higher_is_better=False
        )
        pb_pct_by_i = dict(zip(pb_idx, pb_ranks))

    scored: List[Tuple[float, int]] = []
    value_pcts: List[float] = []
    for i in range(len(filtered)):
        parts: List[float] = []
        if i in pe_pct_by_i:
            parts.append(pe_pct_by_i[i])
        if i in pb_pct_by_i:
            parts.append(pb_pct_by_i[i])
        value_pct = sum(parts) / len(parts) if parts else 0.5
        value_pcts.append(value_pct)
        final = w_liq * liq_pcts[i] + w_val * value_pct
        scored.append((final, i))

    scored.sort(key=lambda x: x[0], reverse=True)
    out: List[AgentCandidate] = []
    for final, i in scored[:pool_cap]:
        t, meta = filtered[i]
        yahoo = tickers[i]
        if not yahoo:
            continue
        pe, pb = pe_vals[i], pb_vals[i]
        out.append(
            AgentCandidate(
                yahoo_ticker=yahoo,
                binance_symbol=t.symbol,
                score=final,
                reason=(
                    f"hybrid={final:.3f} liq_pct={liq_pcts[i]:.2f} "
                    f"val_pct={value_pcts[i]:.2f} "
                    f"volume={t.quote_volume:.0f}"
                ),
                extras={
                    "quote_volume": t.quote_volume,
                    "price_change_percent": t.price_change_percent,
                    "profile": "equity_yahoo",
                    "underlying_type": meta.underlying_type,
                    "contract_type": meta.contract_type,
                    "quant_style": "hybrid",
                    "liq_pct": liq_pcts[i],
                    "value_pct": value_pcts[i],
                    "pe": pe,
                    "pb": pb,
                },
            )
        )
    return out


async def build_quant_shortlist_equity(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BinanceClient,
    held_symbols: Set[str],
    strategy_name: str = "agent_equity",
) -> List[AgentCandidate]:
    """Binance TradFi EQUITY perps → volume or hybrid-ranked quant shortlist."""
    pool_cap = max(config.shortlist_pool_size, config.quant_shortlist)
    try:
        exchange_info = await exchange_client.get_exchange_info()
        by_symbol = _trading_symbol_index(exchange_info.symbols)
        equity_meta: Dict[str, ExchangeSymbol] = {
            sym: meta
            for sym, meta in by_symbol.items()
            if (meta.underlying_type or "").upper() == _EQUITY_UNDERLYING
            and (meta.quote_asset or "").upper() == config.quote_asset.upper()
        }
        tickers = await exchange_client.fetch_all_tickers()
    except Exception as exc:
        logger.warning(f"Quant screener equity: ticker fetch failed: {exc}")
        return []

    if not equity_meta:
        logger.warning("Quant screener equity: no EQUITY USDT perps on exchange")
        return []

    exclude_bases = {
        b.strip().upper() for b in (config.exclude_bases or []) if b.strip()
    }
    quote = config.quote_asset.upper()
    min_vol = float(config.min_quote_volume_usd)
    max_chg = float(config.max_abs_change_pct)
    filtered: List[Tuple[Ticker24h, ExchangeSymbol]] = []
    for t in tickers:
        meta = equity_meta.get(t.symbol.upper())
        if meta is None:
            continue
        base = (meta.base_asset or "").strip().upper()
        if base and base in exclude_bases:
            continue
        if not _passes_volume_filters(
            t,
            quote=quote,
            min_vol=min_vol,
            max_chg=max_chg,
            held_symbols=held_symbols,
            exclude_open=config.exclude_open_symbols,
        ):
            continue
        filtered.append((t, meta))

    if not filtered:
        return []

    style = getattr(config, "quant_style", "volume") or "volume"
    if style == "hybrid":
        pool = await _equity_candidates_hybrid_sort(
            filtered, config=config, pool_cap=pool_cap
        )
    else:
        pool = _equity_candidates_volume_sort(
            filtered, pool_cap=pool_cap, quant_style="volume"
        )
    return sample_agent_candidates(pool, config, strategy_name=strategy_name)


async def build_quant_shortlist(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BaseExchangeClient | None,
    held_symbols: Set[str],
    strategy_name: str = "agent_strategy",
) -> List[AgentCandidate]:
    """Profile-specific stage-1 quant shortlist."""
    if exchange_client is None:
        logger.error(
            f"Quant screener {config.profile} requires exchange_client"
        )
        return []
    if config.profile == "futures_ibkr":
        return await build_quant_shortlist_ibkr_futures(
            config,
            exchange_client=exchange_client,
            held_symbols=held_symbols,
            strategy_name=strategy_name,
        )
    if config.profile == "equity_ibkr":
        from src.agent_pipeline.screener_ibkr_equity import (
            build_quant_shortlist_ibkr_equity,
        )

        return await build_quant_shortlist_ibkr_equity(
            config,
            exchange_client=exchange_client,
            held_symbols=held_symbols,
            strategy_name=strategy_name,
        )
    if config.profile == "crypto_binance":
        return await build_quant_shortlist_crypto(
            config,
            exchange_client=exchange_client,  # type: ignore[arg-type]
            held_symbols=held_symbols,
            strategy_name=strategy_name,
        )
    return await build_quant_shortlist_equity(
        config,
        exchange_client=exchange_client,  # type: ignore[arg-type]
        held_symbols=held_symbols,
        strategy_name=strategy_name,
    )


__all__ = [
    "build_quant_shortlist",
    "build_quant_shortlist_crypto",
    "build_quant_shortlist_equity",
    "held_binance_symbols",
    "held_execution_symbols",
]
