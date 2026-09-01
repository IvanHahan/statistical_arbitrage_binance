"""IBKR futures quant shortlist for agent screener (ADR-023)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Set

from src.agent_pipeline.ibkr_futures_map import futures_root_to_llm_ticker
from src.agent_pipeline.sampling_adapter import sample_agent_candidates
from src.agent_pipeline.schemas import AgentCandidate
from src.infra.exchange.base import BaseExchangeClient
from src.infra.exchange.ibkr_contracts import FUTURES_ROOTS, normalize_symbol
from src.infra.exchange.ibkr_futures_pool import build_ibkr_futures_pool
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig

_DEFAULT_SEMAPHORE = 3


async def build_quant_shortlist_ibkr_futures(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BaseExchangeClient,
    held_symbols: Set[str],
    strategy_name: str = "agent_ibkr",
) -> list[AgentCandidate]:
    """IBKR futures liquid pool → sampled quant shortlist."""
    pool_cap = max(config.shortlist_pool_size, config.quant_shortlist)
    roots = [normalize_symbol(r) for r in config.universe] if config.universe else None

    try:
        entries = await build_ibkr_futures_pool(
            exchange_client,
            roots=roots or list(FUTURES_ROOTS),
            pool_size=pool_cap,
            semaphore_limit=_DEFAULT_SEMAPHORE,
        )
    except Exception as exc:
        logger.warning("Quant screener futures_ibkr: pool build failed: {}", exc)
        return []

    pool: list[AgentCandidate] = []
    for entry in entries:
        root = entry.symbol
        if config.exclude_open_symbols and root in held_symbols:
            continue
        llm_ticker = futures_root_to_llm_ticker(root, config.symbol_map)
        pool.append(
            AgentCandidate(
                yahoo_ticker=llm_ticker,
                execution_symbol=root,
                score=entry.weight,
                reason=f"ibkr_liquidity={entry.weight:.0f} stratum={entry.stratum}",
                extras={
                    "profile": "futures_ibkr",
                    "stratum": entry.stratum,
                    "execution_symbol": root,
                },
            )
        )

    return sample_agent_candidates(pool, config, strategy_name=strategy_name)


__all__ = ["build_quant_shortlist_ibkr_futures"]
