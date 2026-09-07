"""IBKR equity value screener via Finviz → IBKR qualify (ADR-027)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

from src.agent_pipeline.finviz_screener import (
    FinvizRow,
    fetch_finviz_screener_rows,
)
from src.agent_pipeline.sampling_adapter import sample_agent_candidates
from src.agent_pipeline.schemas import AgentCandidate
from src.agent_pipeline.screener import (
    _fetch_yahoo_equity_fundamentals,
    _normalize_hybrid_weights,
    _percentile_ranks,
)
from src.infra.exchange.base import BaseExchangeClient
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig


async def _hybrid_rank_finviz_rows(
    rows: List[FinvizRow],
    *,
    config: "AgentStrategyConfig",
    pool_cap: int,
) -> List[AgentCandidate]:
    w_liq, w_val = _normalize_hybrid_weights(
        config.hybrid_liquidity_weight, config.hybrid_value_weight
    )

    # Fill missing PE from Yahoo (optional fallback per ADR-027).
    pe_vals: List[Optional[float]] = [r.pe for r in rows]
    pb_vals: List[Optional[float]] = [r.pb for r in rows]
    missing_pe_idx = [i for i, pe in enumerate(pe_vals) if pe is None]
    if missing_pe_idx:
        sem = asyncio.Semaphore(8)

        async def _one(i: int) -> Tuple[int, Optional[float], Optional[float]]:
            async with sem:
                pe, pb, _ = await asyncio.to_thread(
                    _fetch_yahoo_equity_fundamentals, rows[i].symbol
                )
                return i, pe, pb

        filled = await asyncio.gather(*[_one(i) for i in missing_pe_idx])
        for i, pe, pb in filled:
            if pe is not None:
                pe_vals[i] = pe
            if pb is not None and pb_vals[i] is None:
                pb_vals[i] = pb

    liq_scores = [
        float(r.volume) if r.volume is not None and r.volume > 0 else 0.0
        for r in rows
    ]
    if all(s <= 0 for s in liq_scores):
        liq_scores = [
            float(r.market_cap) if r.market_cap and r.market_cap > 0 else 1.0
            for r in rows
        ]
    liq_pcts = _percentile_ranks(liq_scores, higher_is_better=True)

    pe_idx = [i for i, v in enumerate(pe_vals) if v is not None and v > 0]
    pb_idx = [i for i, v in enumerate(pb_vals) if v is not None and v > 0]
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
    for i in range(len(rows)):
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
        row = rows[i]
        pe, pb = pe_vals[i], pb_vals[i]
        exec_sym = (row.execution_symbol or row.symbol).strip().upper()
        out.append(
            AgentCandidate(
                yahoo_ticker=row.symbol,
                execution_symbol=exec_sym,
                score=final,
                reason=(
                    f"hybrid={final:.3f} liq_pct={liq_pcts[i]:.2f} "
                    f"val_pct={value_pcts[i]:.2f} pe={pe} pb={pb}"
                ),
                extras={
                    "profile": "equity_ibkr",
                    "quant_style": "hybrid",
                    "universe": "finviz",
                    "execution_symbol": exec_sym,
                    "finviz_symbol": row.symbol,
                    "liq_pct": liq_pcts[i],
                    "value_pct": value_pcts[i],
                    "pe": pe,
                    "pb": pb,
                    "volume": row.volume,
                    "market_cap": row.market_cap,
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
    """Finviz screen → IBKR SMART qualify → hybrid → sample (ADR-027)."""
    max_rows = int(
        getattr(config, "finviz_max_rows", None) or config.scanner_max_rows or 200
    )
    min_vol_label = getattr(config, "finviz_min_avg_volume", None) or "Over 100K"

    rows = await asyncio.to_thread(
        fetch_finviz_screener_rows,
        max_trailing_pe=config.max_trailing_pe,
        max_price_to_book=config.max_price_to_book,
        min_market_cap_usd=config.min_market_cap_usd,
        min_avg_volume_label=min_vol_label,
        max_rows=max_rows,
    )
    if not rows:
        logger.warning("Agent equity_ibkr: Finviz returned no rows")
        return []

    held = {s.upper() for s in held_symbols}
    exclude = {b.strip().upper() for b in (config.exclude_bases or []) if b.strip()}
    filtered: List[FinvizRow] = []
    for row in rows:
        if row.symbol in exclude:
            continue
        if config.exclude_open_symbols and row.symbol in held:
            continue
        filtered.append(row)

    if not filtered:
        return []

    qualify_fn = getattr(exchange_client, "qualify_stock_symbols", None)
    if not callable(qualify_fn):
        logger.error(
            "Agent equity_ibkr: exchange_client lacks qualify_stock_symbols"
        )
        return []

    symbols = [r.symbol for r in filtered]
    try:
        qualified = await qualify_fn(symbols)
    except Exception as exc:
        logger.warning("Agent equity_ibkr: IBKR qualify failed: {}", exc)
        return []

    # Prefer dict input→ib_symbol; accept legacy list of same symbols.
    if isinstance(qualified, dict):
        qmap = {str(k).upper(): str(v).upper() for k, v in qualified.items()}
    else:
        qmap = {str(s).upper(): str(s).upper() for s in qualified}

    matched: List[FinvizRow] = []
    for row in filtered:
        ib_sym = qmap.get(row.symbol.upper())
        if not ib_sym:
            continue
        matched.append(
            FinvizRow(
                symbol=row.symbol,
                pe=row.pe,
                pb=row.pb,
                volume=row.volume,
                market_cap=row.market_cap,
                execution_symbol=ib_sym,
            )
        )
    logger.info(
        "Agent equity_ibkr: {}/{} Finviz symbols qualified on IBKR",
        len(matched),
        len(filtered),
    )
    if not matched:
        return []

    pool_cap = max(config.shortlist_pool_size, config.quant_shortlist)
    pool = await _hybrid_rank_finviz_rows(
        matched, config=config, pool_cap=pool_cap
    )
    if not pool:
        return []
    return sample_agent_candidates(pool, config, strategy_name=strategy_name)


__all__ = ["build_quant_shortlist_ibkr_equity"]
