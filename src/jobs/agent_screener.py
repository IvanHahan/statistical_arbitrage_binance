"""Agent universe screener + in-process analysis job (ADR-020).

Funnel: quant shortlist → optional LLM rank → TradingAgents analysis →
``AGENT_DECISIONS`` for the paired ``AgentStrategy`` instance.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, List, Optional

from src.agent_pipeline.analyzer import AssetType, analyze_candidate
from src.agent_pipeline.ranker import rank_candidates_llm
from src.agent_pipeline.schemas import AgentCandidate
from src.agent_pipeline.screener import build_quant_shortlist, held_binance_symbols
from src.infra.exchange import BinanceClient
from src.jobs.base import BaseJob, JobState
from src.services.event_bus import EventType, get_bus
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategy, AgentStrategyConfig


class AgentScreenerJob(BaseJob):
    """Screen, rank, analyze candidates, publish agent decisions."""

    def __init__(
        self,
        strategy: "AgentStrategy",
        config: "AgentStrategyConfig",
        *,
        exchange_client: Optional[BinanceClient] = None,
    ) -> None:
        super().__init__()
        self.strategy = strategy
        self.config = config
        self.strategy_name = strategy.strategy_name
        self.exchange_client = exchange_client
        self._interval_sec = float(config.screener_interval_sec)
        self._lock = asyncio.Lock()

    @property
    def job_id(self) -> str:
        return f"agent_screener:{self.strategy_name}"

    @property
    def interval_sec(self) -> float:
        return self._interval_sec

    async def skip_state(self) -> JobState | None:
        if not self.strategy.is_running:
            return JobState.BLOCKED_STRATEGY
        if not self.strategy.can_open_positions:
            return JobState.BLOCKED_STRATEGY
        try:
            active = await self.strategy.position_crud.get_active_positions(
                strategy_type=self.strategy_name
            )
        except Exception as exc:
            logger.warning(
                f"AgentScreenerJob '{self.strategy_name}': position gate failed: {exc}"
            )
            return JobState.BLOCKED
        if len(active) >= self.config.max_positions:
            logger.info(
                f"AgentScreenerJob '{self.strategy_name}': "
                f"{len(active)}/{self.config.max_positions} positions — skip"
            )
            return JobState.BLOCKED_ACTIVE
        return None

    async def _available_entry_slots(self) -> int:
        active = await self.strategy.position_crud.get_active_positions(
            strategy_type=self.strategy_name
        )
        return max(0, self.config.max_positions - len(active))

    def _asset_type(self) -> AssetType:
        if self.config.profile == "crypto_binance":
            return "crypto"
        return "stock"

    async def _select_candidates(self, slots: int) -> List[AgentCandidate]:
        active = await self.strategy.position_crud.get_active_positions(
            strategy_type=self.strategy_name
        )
        held = held_binance_symbols(active)
        shortlist = await build_quant_shortlist(
            self.config,
            exchange_client=self.exchange_client,
            held_symbols=held,
        )
        if not shortlist:
            return []

        pick_n = min(slots, max(1, self.config.top_k))
        if self.config.screen_mode == "llm_rank":
            return await rank_candidates_llm(shortlist, pick_n, self.config)
        return shortlist[:pick_n]

    async def run(self) -> None:
        if self._lock.locked():
            logger.info(
                f"AgentScreenerJob for '{self.strategy_name}' already running; skip"
            )
            return
        async with self._lock:
            slots = await self._available_entry_slots()
            if slots <= 0:
                logger.info(
                    f"AgentScreenerJob '{self.strategy_name}': no entry slots"
                )
                return
            candidates = await self._select_candidates(slots)
            if not candidates:
                logger.info(
                    f"AgentScreenerJob '{self.strategy_name}': no candidates"
                )
                return
            candidates = candidates[:slots]
            asset_type = self._asset_type()
            dry_run = bool(self.config.analysis_dry_run)
            published = 0
            for cand in candidates:
                decision = await analyze_candidate(
                    strategy_name=self.strategy_name,
                    candidate=cand,
                    asset_type=asset_type,
                    dry_run=dry_run,
                )
                await get_bus().publish(
                    EventType.AGENT_DECISIONS,
                    decision.model_dump(mode="json"),
                )
                published += 1
            logger.info(
                f"AgentScreenerJob '{self.strategy_name}' published "
                f"{published} decisions (dry_run={dry_run}, "
                f"mode={self.config.screen_mode})"
            )


__all__ = ["AgentScreenerJob"]
