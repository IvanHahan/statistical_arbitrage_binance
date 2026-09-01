"""IBKR futures quant anomaly screener for agent (ADR-024)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Dict, Set

from src.agent_pipeline.ibkr_futures_map import futures_root_to_llm_ticker
from src.agent_pipeline.ibkr_quant_features import (
    build_composite_scores,
    compute_raw_features,
)
from src.agent_pipeline.sampling_adapter import sample_agent_candidates
from src.agent_pipeline.schemas import AgentCandidate
from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_scanner import resolve_ibkr_futures_roots
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig

_DEFAULT_SEMAPHORE = 5


async def _fetch_news_score(root: str) -> float:
    """Optional headline spike proxy via DuckDuckGo (best-effort)."""
    try:
        from src.agent_pipeline.ranker_web import search_web_summary

        yahoo = futures_root_to_llm_ticker(root)
        summary = await asyncio.to_thread(
            search_web_summary,
            f"{yahoo} futures news",
            max_results=5,
        )
        return float(len((summary or "").split("\n")))
    except Exception as exc:
        logger.debug("News score failed for {}: {}", root, exc)
        return 0.0


async def build_quant_shortlist_ibkr_anomaly(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BaseExchangeClient,
    held_symbols: Set[str],
    strategy_name: str = "agent_ibkr",
) -> list[AgentCandidate]:
    """Scanner roots → quant anomaly score → top pool → sample shortlist."""
    scanned = await resolve_ibkr_futures_roots(
        exchange_client,
        scan_code=config.scanner_scan_code,
        instrument=config.scanner_instrument,
        location_code=config.scanner_location_code,
        max_rows=config.scanner_max_rows,
        cache_ttl_sec=float(config.screener_interval_sec),
    )
    if not scanned:
        logger.warning("Agent IBKR quant screener: scanner returned no roots")
        return []

    roots = [s.symbol for s in scanned if s.symbol not in held_symbols]
    if not roots:
        return []

    lookback = max(20, int(config.quant_lookback_days))
    sem = asyncio.Semaphore(_DEFAULT_SEMAPHORE)

    async def _one(root: str) -> tuple[str, Dict[str, float]] | None:
        async with sem:
            try:
                candles = await exchange_client.fetch_ohlcv(
                    root,
                    timeframe="1d",
                    limit=lookback + 5,
                )
            except Exception as exc:
                logger.debug("OHLCV fetch failed for {}: {}", root, exc)
                return None
            if not candles:
                return None
            return root, compute_raw_features(root, candles)

    results = await asyncio.gather(*[_one(r) for r in roots])
    raw_by_symbol: Dict[str, Dict[str, float]] = {}
    for item in results:
        if not item:
            continue
        sym, feats = item
        raw_by_symbol[sym] = feats
    if not raw_by_symbol:
        return []

    news_scores: Dict[str, float] = {}
    if config.quant_news_enabled:
        news_roots = roots[: min(30, len(roots))]
        news_results = await asyncio.gather(*[_fetch_news_score(r) for r in news_roots])
        news_scores = dict(zip(news_roots, news_results))

    ranked = build_composite_scores(
        raw_by_symbol,
        weights=config.quant_weights,
        news_scores=news_scores,
    )
    pool_cap = max(1, config.quant_pool_size)
    top = ranked[:pool_cap]

    pool: list[AgentCandidate] = []
    for vec in top:
        llm = futures_root_to_llm_ticker(vec.symbol, config.symbol_map)
        pool.append(
            AgentCandidate(
                yahoo_ticker=llm,
                execution_symbol=vec.symbol,
                score=vec.composite,
                reason=(
                    f"anomaly={vec.composite:.3f} vol_z={vec.volume_z:.2f} "
                    f"gap={vec.gap_pct:.3f} mom={vec.momentum:.3f}"
                ),
                extras={
                    "profile": "futures_ibkr",
                    "quant_style": "anomaly",
                    "execution_symbol": vec.symbol,
                    "volume_z": vec.volume_z,
                    "gap_pct": vec.gap_pct,
                    "atr_ratio": vec.atr_ratio,
                    "momentum": vec.momentum,
                },
            )
        )

    return sample_agent_candidates(pool, config, strategy_name=strategy_name)


__all__ = ["build_quant_shortlist_ibkr_anomaly"]
