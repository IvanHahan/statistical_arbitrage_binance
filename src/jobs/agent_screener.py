"""Agent universe screener + in-process analysis job (ADR-020).

Screens a universe, runs TradingAgents via ``agent_pipeline.analyzer``
(``asyncio.to_thread``), and publishes ``AGENT_DECISIONS`` for the paired
``AgentStrategy`` instance.

Profiles: ``crypto_binance`` (Binance volume/movers) and ``equity_yahoo``
(configured universe; optional score by list order).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, List, Optional

from src.agent_pipeline.analyzer import AssetType, analyze_candidate
from src.agent_pipeline.schemas import AgentCandidate
from src.agent_pipeline.symbol_map import binance_to_yahoo, resolve_binance_symbol
from src.infra.exchange import BinanceClient
from src.jobs.base import BaseJob, JobState
from src.services.event_bus import EventType, get_bus
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategy, AgentStrategyConfig


class AgentScreenerJob(BaseJob):
    """Screen a universe, analyze candidates, publish agent decisions."""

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
        """How many new positions this strategy may still open."""
        active = await self.strategy.position_crud.get_active_positions(
            strategy_type=self.strategy_name
        )
        return max(0, self.config.max_positions - len(active))

    def _asset_type(self) -> AssetType:
        if self.config.profile == "crypto_binance":
            return "crypto"
        return "stock"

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
            candidates = (await self._screen())[:slots]
            if not candidates:
                logger.info(
                    f"AgentScreenerJob '{self.strategy_name}': no candidates"
                )
                return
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
                f"{published} decisions (dry_run={dry_run})"
            )

    async def _screen(self) -> List[AgentCandidate]:
        profile = self.config.profile
        if profile == "crypto_binance":
            return await self._screen_crypto_binance()
        return self._screen_equity_yahoo()

    async def _screen_crypto_binance(self) -> List[AgentCandidate]:
        client = self.exchange_client
        if client is None:
            logger.error("AgentScreenerJob crypto profile needs exchange_client")
            return []
        top_k = max(1, self.config.top_k)
        scan_n = max(top_k * 3, top_k)
        try:
            exchange_info = await client.get_exchange_info()
            valid = {
                s.symbol for s in exchange_info.symbols if s.status == "TRADING"
            }
            tickers = await client.fetch_all_tickers()
        except Exception as exc:
            logger.warning(f"AgentScreenerJob failed to fetch tickers: {exc}")
            return []

        quote = self.config.quote_asset.upper()
        filtered = [
            t
            for t in tickers
            if t.symbol.endswith(quote)
            and t.quote_volume > 0
            and t.last_price > 0
            and (not valid or t.symbol in valid)
        ]
        filtered.sort(
            key=lambda t: (t.quote_volume, abs(t.price_change_percent)),
            reverse=True,
        )
        picked = filtered[:scan_n][:top_k]
        out: List[AgentCandidate] = []
        for t in picked:
            yahoo = binance_to_yahoo(t.symbol)
            out.append(
                AgentCandidate(
                    yahoo_ticker=yahoo,
                    binance_symbol=t.symbol,
                    score=float(t.quote_volume),
                    reason=(
                        f"volume={t.quote_volume:.0f} "
                        f"chg={t.price_change_percent:.2f}%"
                    ),
                )
            )
        return out

    def _screen_equity_yahoo(self) -> List[AgentCandidate]:
        universe = list(self.config.universe or [])
        if not universe:
            logger.warning(
                f"AgentScreenerJob equity profile for {self.strategy_name} "
                f"has empty universe"
            )
            return []
        top_k = max(1, self.config.top_k)
        out: List[AgentCandidate] = []
        for idx, ticker in enumerate(universe[:top_k]):
            yahoo = ticker.strip().upper()
            binance = resolve_binance_symbol(
                yahoo,
                symbol_map=self.config.symbol_map,
                default_quote=self.config.quote_asset,
            )
            out.append(
                AgentCandidate(
                    yahoo_ticker=yahoo,
                    binance_symbol=binance,
                    score=float(len(universe) - idx),
                    reason="configured_universe",
                )
            )
        return out


__all__ = ["AgentScreenerJob"]
