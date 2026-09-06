"""IBKR STK equity value screener (ADR-026).

Scanner → Yahoo PE/PB hybrid rank → sample shortlist.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

from src.agent_pipeline.sampling_adapter import sample_agent_candidates
from src.agent_pipeline.schemas import AgentCandidate
from src.agent_pipeline.screener import (
    _fetch_yahoo_equity_fundamentals,
    _normalize_hybrid_weights,
    _percentile_ranks,
)
from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_scanner import (
    ScannedRoot,
    resolve_ibkr_stock_symbols,
)
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig


def _passes_value_gates(
    pe: Optional[float],
    pb: Optional[float],
    market_cap: Optional[float],
    *,
    max_trailing_pe: Optional[float],
    max_price_to_book: Optional[float],
    min_market_cap_usd: Optional[float],
) -> bool:
    if max_trailing_pe is not None:
        if pe is None or pe <= 0 or pe > max_trailing_pe:
            return False
    if max_price_to_book is not None:
        if pb is None or pb <= 0 or pb > max_price_to_book:
            return False
    if min_market_cap_usd is not None:
        if market_cap is None or market_cap < min_market_cap_usd:
            return False
    return True


async def _hybrid_rank_stocks(
    scanned: List[ScannedRoot],
    *,
    config: "AgentStrategyConfig",
    pool_cap: int,
) -> List[AgentCandidate]:
    w_liq, w_val = _normalize_hybrid_weights(
        config.hybrid_liquidity_weight, config.hybrid_value_weight
    )
    liq_scores = [float(s.scanner_weight) for s in scanned]
    liq_pcts = _percentile_ranks(liq_scores, higher_is_better=True)

    logger.info(
        "Agent equity_ibkr: fetching Yahoo PE/PB for {} scanner symbol(s)",
        len(scanned),
    )
    sem = asyncio.Semaphore(8)

    async def _one(
        sym: str,
    ) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        async with sem:
            return await asyncio.to_thread(_fetch_yahoo_equity_fundamentals, sym)

    metrics = await asyncio.gather(*[_one(s.symbol) for s in scanned])

    gated_idx: List[int] = []
    pe_vals: List[Optional[float]] = []
    pb_vals: List[Optional[float]] = []
    mcap_vals: List[Optional[float]] = []
    for i, (pe, pb, mcap) in enumerate(metrics):
        pe_vals.append(pe)
        pb_vals.append(pb)
        mcap_vals.append(mcap)
        if _passes_value_gates(
            pe,
            pb,
            mcap,
            max_trailing_pe=config.max_trailing_pe,
            max_price_to_book=config.max_price_to_book,
            min_market_cap_usd=config.min_market_cap_usd,
        ):
            gated_idx.append(i)

    if not gated_idx:
        logger.warning(
            "Agent equity_ibkr: all {} scanner names failed value gates "
            "(max_trailing_pe={!r}, max_price_to_book={!r})",
            len(scanned),
            config.max_trailing_pe,
            config.max_price_to_book,
        )
        return []

    logger.info(
        "Agent equity_ibkr: {}/{} symbols passed value gates",
        len(gated_idx),
        len(scanned),
    )

    pe_idx = [i for i in gated_idx if pe_vals[i] is not None]
    pb_idx = [i for i in gated_idx if pb_vals[i] is not None]
    pe_pct_by_i: Dict[int, float] = {}
    pb_pct_by_i: Dict[int, float] = {}
    if pe_idx:
        pe_ranks = _percentile_ranks(
            [float(v) for v in (pe_vals[i] for i in pe_idx) if v is not None],
            higher_is_better=False,
        )
        pe_pct_by_i = dict(zip(pe_idx, pe_ranks))
    if pb_idx:
        pb_ranks = _percentile_ranks(
            [float(v) for v in (pb_vals[i] for i in pb_idx) if v is not None],
            higher_is_better=False,
        )
        pb_pct_by_i = dict(zip(pb_idx, pb_ranks))

    scored: List[Tuple[float, int]] = []
    value_pcts: Dict[int, float] = {}
    for i in gated_idx:
        parts: List[float] = []
        if i in pe_pct_by_i:
            parts.append(pe_pct_by_i[i])
        if i in pb_pct_by_i:
            parts.append(pb_pct_by_i[i])
        value_pct = sum(parts) / len(parts) if parts else 0.5
        value_pcts[i] = value_pct
        final = w_liq * liq_pcts[i] + w_val * value_pct
        scored.append((final, i))

    scored.sort(key=lambda x: x[0], reverse=True)
    out: List[AgentCandidate] = []
    for final, i in scored[:pool_cap]:
        hit = scanned[i]
        sym = hit.symbol
        pe, pb, mcap = pe_vals[i], pb_vals[i], mcap_vals[i]
        out.append(
            AgentCandidate(
                yahoo_ticker=sym,
                execution_symbol=sym,
                score=final,
                reason=(
                    f"hybrid={final:.3f} liq_pct={liq_pcts[i]:.2f} "
                    f"val_pct={value_pcts[i]:.2f} pe={pe} pb={pb}"
                ),
                extras={
                    "profile": "equity_ibkr",
                    "quant_style": "hybrid",
                    "execution_symbol": sym,
                    "liq_pct": liq_pcts[i],
                    "value_pct": value_pcts[i],
                    "pe": pe,
                    "pb": pb,
                    "market_cap": mcap,
                    "scanner_rank": hit.rank,
                },
            )
        )
    return out


async def build_quant_shortlist_ibkr_equity(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BaseExchangeClient,
    held_symbols: Set[str],
    strategy_name: str = "agent_ibkr_value",
) -> list[AgentCandidate]:
    """STK scanner → Yahoo PE/PB hybrid → sample shortlist (ADR-026)."""
    scanned = await resolve_ibkr_stock_symbols(
        exchange_client,
        scan_code=config.scanner_scan_code,
        instrument=config.scanner_instrument,
        location_code=config.scanner_location_code,
        max_rows=config.scanner_max_rows,
        cache_ttl_sec=float(config.screener_interval_sec),
    )
    if not scanned:
        logger.warning("Agent equity_ibkr: scanner returned no STK symbols")
        return []

    held = {s.upper() for s in held_symbols}
    exclude = {b.strip().upper() for b in (config.exclude_bases or []) if b.strip()}
    pool_hits: List[ScannedRoot] = []
    for s in scanned:
        if s.symbol in exclude:
            continue
        if config.exclude_open_symbols and s.symbol in held:
            continue
        pool_hits.append(s)

    if not pool_hits:
        return []

    pool_cap = max(config.shortlist_pool_size, config.quant_shortlist)
    style = getattr(config, "quant_style", "hybrid") or "hybrid"
    if style != "hybrid":
        logger.warning(
            "equity_ibkr prefers quant_style=hybrid; got {!r} — using hybrid",
            style,
        )

    pool = await _hybrid_rank_stocks(pool_hits, config=config, pool_cap=pool_cap)
    if not pool:
        return []
    return sample_agent_candidates(pool, config, strategy_name=strategy_name)


__all__ = ["build_quant_shortlist_ibkr_equity"]
