"""IBKR futures quant shortlist for agent screener (ADR-023 / ADR-024)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Set

from src.agent_pipeline.schemas import AgentCandidate
from src.agent_pipeline.screener_ibkr_quant import build_quant_shortlist_ibkr_anomaly
from src.infra.exchange.base import BaseExchangeClient

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig


async def build_quant_shortlist_ibkr_futures(
    config: "AgentStrategyConfig",
    *,
    exchange_client: BaseExchangeClient,
    held_symbols: Set[str],
    strategy_name: str = "agent_ibkr",
) -> list[AgentCandidate]:
    """IBKR agent screener entrypoint (scanner + quant anomaly)."""
    if config.quant_style != "anomaly":
        raise ValueError(
            f"futures_ibkr requires quant_style=anomaly, got {config.quant_style!r}"
        )
    return await build_quant_shortlist_ibkr_anomaly(
        config,
        exchange_client=exchange_client,
        held_symbols=held_symbols,
        strategy_name=strategy_name,
    )


__all__ = ["build_quant_shortlist_ibkr_futures"]
