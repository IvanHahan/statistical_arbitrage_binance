"""AgentStrategy — scheduled TradingAgents funnel + policy (ADR-025).

One :class:`~src.strategies.job_strategy.JobStrategy`: quant → rank →
analyze → ``handle_decision`` → ``TRADE_SIGNAL``. Protective exits remain
on :class:`~src.services.position_monitor_service.PositionMonitorService`.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Iterator, List, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from src.agent_pipeline.analyzer import AssetType, analyze_candidate
from src.agent_pipeline.pipeline import (
    TradingAgentsPipeline,
    TradingAgentsPipelineConfig,
)
from src.agent_pipeline.ranker import rank_candidates_llm
from src.agent_pipeline.schemas import AgentCandidate, AgentDecisionPayload
from src.agent_pipeline.screener import (
    build_quant_shortlist,
    held_execution_symbols,
)
from src.agent_pipeline.symbol_map import resolve_binance_symbol
from src.data_operations.positions import PositionCRUD
from src.domain import Signal, TradeLeg
from src.infra.exchange.base import BaseExchangeClient
from src.agent_pipeline.analyzer import resolve_futures_trade_action
from src.jobs.base import JobState
from src.services.event_bus import EventType, get_bus
from src.strategies.job_strategy import JobStrategy
from src.utils.alerts import publish_alert
from src.utils.logging import logger
from src.utils.market_hours import TradingSessionConfig, is_session_open


class AgentStrategyConfig(BaseModel):
    """Configuration for an AgentStrategy instance."""

    profile: Literal[
        "crypto_binance", "equity_yahoo", "futures_ibkr", "equity_ibkr"
    ] = "crypto_binance"
    top_k: int = 5
    screener_interval_sec: float = 86400.0
    quote_asset: str = "USDT"
    universe: List[str] = Field(default_factory=list)
    symbol_map: Dict[str, str] = Field(default_factory=dict)
    max_positions: int = 3
    min_action: Literal["Buy", "Sell", "Hold"] = "Hold"
    # Actions that may open risk when running full.
    trade_actions: List[str] = Field(default_factory=lambda: ["Buy", "Sell"])
    default_confidence: float = 0.6
    # When set, written to signal.metadata["position_budget_usd"] and overrides
    # trade_manager.position_budget_usd for agent opens only.
    position_budget_size: Optional[float] = None
    stop_loss_pct: Optional[float] = None
    # Seconds. Stamped on open; monitor takes min(stamped, global) per ADR-018.
    max_holding_period: Optional[float] = None
    # Optional per-position risk (ADR-018 extension). When set, stamped into
    # Signal.metadata so PositionMonitorService can trail/TP agents without
    # enabling a global trail (global trailing_stop_pct stays null for baskets).
    trailing_stop_pct: Optional[float] = None
    trailing_stop_activation_pct: Optional[float] = None
    take_profit_pct: Optional[float] = None
    take_profit_usd: Optional[float] = None
    # Screener funnel (quant → optional LLM rank → TradingAgents)
    quant_shortlist: int = 30
    min_quote_volume_usd: float = 5_000_000.0
    max_abs_change_pct: float = 25.0
    # Equity stage-1 sort: volume / hybrid (Binance); anomaly (IBKR futures).
    quant_style: Literal["volume", "hybrid", "anomaly"] = "volume"
    hybrid_liquidity_weight: float = 0.5
    hybrid_value_weight: float = 0.5
    quant_pool_size: int = Field(
        default=100,
        ge=1,
        description="IBKR anomaly: top-K roots after composite quant score.",
    )
    quant_lookback_days: int = Field(
        default=60,
        ge=20,
        description="Daily OHLCV lookback for IBKR quant anomaly features.",
    )
    quant_weights: Dict[str, float] = Field(
        default_factory=lambda: {
            "volume_z": 0.3,
            "gap_atr": 0.25,
            "momentum": 0.35,
            "news": 0.1,
        },
        description="Weights for IBKR quant anomaly composite score.",
    )
    quant_news_enabled: bool = Field(
        default=False,
        description="Optional DuckDuckGo headline spike (rate-limited subset).",
    )
    scanner_scan_code: str = Field(
        default="MOST_ACTIVE",
        description="IBKR Market Scanner scanCode (futures_ibkr).",
    )
    scanner_instrument: str = Field(
        default="FUT.US",
        description=(
            "IBKR scanner instrument filter "
            "(FUT.US for futures; STK for equity_ibkr)."
        ),
    )
    scanner_location_code: str = Field(
        default="",
        description=(
            "Optional IBKR scanner locationCode "
            "(equity_ibkr default via YAML: STK.US.MAJOR)."
        ),
    )
    scanner_max_rows: int = Field(
        default=300,
        ge=1,
        description="Max scanner rows for IBKR agent/basket universe.",
    )
    # equity_ibkr Yahoo/Finviz value hard gates (None = no Finviz PE/PB filter).
    max_trailing_pe: Optional[float] = Field(
        default=None,
        description="Drop names with missing/negative PE or PE above this.",
    )
    max_price_to_book: Optional[float] = Field(
        default=None,
        description="Drop names with missing/negative PB or PB above this.",
    )
    min_market_cap_usd: Optional[float] = Field(
        default=None,
        description="Drop names below this market cap when set.",
    )
    finviz_max_rows: Optional[int] = Field(
        default=None,
        ge=1,
        description=(
            "Max Finviz screener rows for equity_ibkr (ADR-027). "
            "Falls back to scanner_max_rows when unset."
        ),
    )
    finviz_min_avg_volume: str = Field(
        default="Over 100K",
        description="Finviz Average Volume filter label for equity_ibkr.",
    )
    # Drop these Binance base assets before ranking (leveraged / junk ETFs).
    exclude_bases: List[str] = Field(default_factory=list)
    screen_mode: Literal["volume", "llm_rank"] = "llm_rank"
    rank_model: str = ""
    rank_nooa_max_iterations: int = 20
    exclude_open_symbols: bool = True
    # Shortlist sampling (stage 1b): pool → sample → optional LLM rank → TradingAgents
    shortlist_pool_size: int = Field(
        default=150,
        ge=1,
        description="Score-ranked pool size before sampling.",
    )
    sample_method: Literal["top_n", "weighted", "stratified", "epsilon", "rotate"] = (
        "top_n"
    )
    sample_epsilon: float = Field(default=0.2, ge=0.0, le=1.0)
    sample_seed: Literal["daily", "hourly", "random"] = "daily"
    sample_weight_alpha: float = Field(default=0.5, ge=0.0, le=1.0)
    core_tickers: List[str] = Field(
        default_factory=list,
        description="Yahoo or Binance symbols always included when present in pool.",
    )
    analysts: Optional[List[str]] = Field(
        default=None,
        description=(
            "Override ``TradingAgentsPipelineConfig.analysts`` / "
            "``TRADING_AGENTS_ANALYSTS`` for this instance only."
        ),
    )

    @field_validator("analysts", mode="before")
    @classmethod
    def _parse_analysts(cls, value: object) -> Optional[list[str]]:
        if value is None:
            return None
        return TradingAgentsPipelineConfig.parse_analysts(value)


def is_agent_strategy(name: str) -> bool:
    """Return True for agent strategy instance names (ADR-020)."""
    return name == "agent_strategy" or name.startswith("agent_")


def iter_agent_strategy_entries(
    strategies: dict[str, Any],
) -> Iterator[tuple[str, Any]]:
    """Yield ``(name, config)`` for each agent instance in YAML ``strategies:``."""
    for name, config in strategies.items():
        if is_agent_strategy(name):
            yield name, config


class AgentStrategy(JobStrategy):
    """Scheduled agent: screen / analyze / apply policy in one job."""

    def __init__(
        self,
        config: AgentStrategyConfig,
        position_crud: PositionCRUD,
        *,
        exchange_client: Optional[BaseExchangeClient] = None,
        trading_agents_pipeline: TradingAgentsPipeline | None = None,
        db_pool: Optional[Any] = None,
        strategy_name: Optional[str] = None,
        trading_session: Optional[TradingSessionConfig] = None,
    ) -> None:
        name = strategy_name or "agent_strategy"
        super().__init__(strategy_name=name)
        self.config = config
        self.position_crud = position_crud
        self.exchange_client = exchange_client
        self._trading_agents_pipeline = trading_agents_pipeline
        self._db_pool = db_pool
        self._trading_session = trading_session
        self._interval_sec = float(config.screener_interval_sec)
        self._lock = asyncio.Lock()

    @property
    def job_id(self) -> str:
        return f"agent:{self.strategy_name}"

    @property
    def interval_sec(self) -> float:
        return self._interval_sec

    @property
    def trading_session(self) -> Optional[TradingSessionConfig]:
        return self._trading_session

    async def skip_state(self) -> JobState | None:
        blocked = await super().skip_state()
        if blocked is not None:
            return blocked
        if not is_session_open(cfg=self._trading_session):
            logger.info(
                f"AgentStrategy '{self.strategy_name}': "
                f"market session closed — skip"
            )
            return JobState.BLOCKED_MARKET_HOURS
        try:
            active = await self.position_crud.get_active_positions(
                strategy_type=self.strategy_name
            )
        except Exception as exc:
            logger.warning(
                f"AgentStrategy '{self.strategy_name}': position gate failed: {exc}"
            )
            return JobState.BLOCKED
        if len(active) >= self.config.max_positions:
            logger.info(
                f"AgentStrategy '{self.strategy_name}': "
                f"{len(active)}/{self.config.max_positions} positions — skip"
            )
            return JobState.BLOCKED_ACTIVE
        return None

    async def _available_entry_slots(self) -> int:
        active = await self.position_crud.get_active_positions(
            strategy_type=self.strategy_name
        )
        return max(0, self.config.max_positions - len(active))

    def _asset_type(self) -> AssetType:
        if self.config.profile == "crypto_binance":
            return "crypto"
        return "stock"

    async def _select_candidates(self) -> List[AgentCandidate]:
        """Quant shortlist → ranker; always take ``top_k`` for analysis."""
        active = await self.position_crud.get_active_positions(
            strategy_type=self.strategy_name
        )
        held = held_execution_symbols(active)
        shortlist = await build_quant_shortlist(
            self.config,
            exchange_client=self.exchange_client,
            held_symbols=held,
            strategy_name=self.strategy_name,
        )
        if not shortlist:
            return []

        pick_n = max(1, self.config.top_k)
        if self.config.screen_mode == "llm_rank":
            return await rank_candidates_llm(shortlist, pick_n, self.config)
        return shortlist[:pick_n]

    async def run(self) -> None:
        if self._lock.locked():
            logger.info(
                f"AgentStrategy '{self.strategy_name}' already running; skip"
            )
            return
        async with self._lock:
            open_budget = await self._available_entry_slots()
            if open_budget <= 0:
                logger.info(
                    f"AgentStrategy '{self.strategy_name}': no entry slots"
                )
                return
            candidates = await self._select_candidates()
            if not candidates:
                logger.info(
                    f"AgentStrategy '{self.strategy_name}': no candidates"
                )
                return
            asset_type = self._asset_type()
            trade_actions = {
                a for a in self.config.trade_actions if a in ("Buy", "Sell")
            }
            handled = 0
            for cand in candidates:
                if open_budget <= 0:
                    logger.info(
                        f"AgentStrategy '{self.strategy_name}': "
                        f"open slots exhausted after {handled} decision(s); "
                        f"skipping remaining {len(candidates) - handled}"
                    )
                    break
                decision = await analyze_candidate(
                    strategy_name=self.strategy_name,
                    candidate=cand,
                    asset_type=asset_type,
                    pipeline=self._trading_agents_pipeline,
                    strategy_config=self.config,
                )
                await self.handle_decision(decision)
                handled += 1
                # Count only futures-intent trades (Sell without short thesis
                # must not consume entry slots).
                trade_action = resolve_futures_trade_action(
                    decision.action,
                    rating=decision.rating,
                    summary=decision.summary,
                )
                if trade_action in trade_actions:
                    open_budget -= 1
            logger.info(
                f"AgentStrategy '{self.strategy_name}' handled "
                f"{handled} decisions (mode={self.config.screen_mode})"
            )

    async def handle_decision(self, decision: AgentDecisionPayload) -> None:
        """Apply policy gates and optionally emit a trade signal."""
        if decision.extras.get("analysis_failed"):
            await publish_alert(
                f"Agent {self.strategy_name}: analysis FAILED for "
                f"{decision.yahoo_ticker}\n{decision.summary[:500]}",
                level="warning",
            )
            return

        if self.config.profile in ("futures_ibkr", "equity_ibkr"):
            execution_symbol = (decision.execution_symbol or "").strip().upper()
            if not execution_symbol:
                await publish_alert(
                    f"Agent {self.strategy_name}: skip {decision.yahoo_ticker} "
                    f"— no execution_symbol (action={decision.action})",
                    level="warning",
                )
                return
            trade_symbol = execution_symbol
        else:
            binance_symbol = decision.binance_symbol or resolve_binance_symbol(
                decision.yahoo_ticker,
                symbol_map=self.config.symbol_map,
                default_quote=self.config.quote_asset,
            )
            if not binance_symbol:
                await publish_alert(
                    f"Agent {self.strategy_name}: skip {decision.yahoo_ticker} "
                    f"— no Binance symbol map (action={decision.action})",
                    level="warning",
                )
                return
            trade_symbol = binance_symbol

        raw_action = decision.action
        action = resolve_futures_trade_action(
            raw_action,
            rating=decision.rating,
            summary=decision.summary,
        )
        if action == "Hold" or action not in self.config.trade_actions:
            if raw_action == "Sell" and action == "Hold":
                reason = "Sell without explicit short thesis — no short"
            elif (decision.rating or "").strip().lower() == "underweight":
                reason = "Underweight → no short"
            else:
                reason = f"{raw_action} (no trade)"
            await publish_alert(
                f"Agent {self.strategy_name}: {decision.yahoo_ticker} "
                f"→ {reason}\n{decision.summary[:400]}",
                level="info",
            )
            return

        if not self.can_open_positions:
            await publish_alert(
                f"Agent {self.strategy_name}: exit-only/stopped — "
                f"ignored {action} on {trade_symbol}",
                level="info",
            )
            return

        active = await self.position_crud.get_active_positions(
            strategy_type=self.strategy_name
        )
        if len(active) >= self.config.max_positions:
            await publish_alert(
                f"Agent {self.strategy_name}: max_positions="
                f"{self.config.max_positions} — skip {trade_symbol}",
                level="warning",
            )
            return

        if any(
            any(leg.symbol == trade_symbol for leg in pos.legs) for pos in active
        ):
            await publish_alert(
                f"Agent {self.strategy_name}: already in {trade_symbol} — skip",
                level="info",
            )
            return

        side: Literal["BUY", "SELL"] = "BUY" if action == "Buy" else "SELL"
        confidence = decision.confidence
        if confidence is None:
            confidence = self.config.default_confidence
        confidence = max(0.0, min(1.0, float(confidence)))

        metadata: Dict[str, Any] = {
            "yahoo_ticker": decision.yahoo_ticker,
            "rating": decision.rating,
            "action": action,
            "raw_action": raw_action,
            "summary": decision.summary[:2000],
            "analysis_date": decision.analysis_date,
            "source": "tradingagents",
            "short_thesis_required": action == "Sell",
        }
        if decision.execution_symbol:
            metadata["execution_symbol"] = decision.execution_symbol
        if self.config.stop_loss_pct is not None:
            metadata["stop_loss_pct"] = self.config.stop_loss_pct
        if self.config.max_holding_period is not None:
            metadata["max_holding_period"] = self.config.max_holding_period
        if self.config.trailing_stop_pct is not None:
            metadata["trailing_stop_pct"] = self.config.trailing_stop_pct
        if self.config.trailing_stop_activation_pct is not None:
            metadata["trailing_stop_activation_pct"] = (
                self.config.trailing_stop_activation_pct
            )
        if self.config.take_profit_pct is not None:
            metadata["take_profit_pct"] = self.config.take_profit_pct
        if self.config.take_profit_usd is not None:
            metadata["take_profit_usd"] = self.config.take_profit_usd
        if self.config.position_budget_size is not None:
            metadata["position_budget_usd"] = self.config.position_budget_size

        leg = TradeLeg(symbol=trade_symbol, side=side)
        signal = Signal(
            id=str(uuid4()),
            strategy=self.strategy_name,
            signal_type="OPEN",
            legs=[leg],
            confidence=confidence,
            metadata=metadata,
        )
        await get_bus().publish(
            EventType.TRADE_SIGNAL,
            {"data": signal.model_dump_json()},
        )
        await publish_alert(
            f"Agent {self.strategy_name}: {action} {trade_symbol} "
            f"(yahoo={decision.yahoo_ticker}, conf={confidence:.2f})\n"
            f"{decision.summary[:400]}",
            level="info",
        )
        logger.info(
            f"{self.strategy_name} emitted OPEN {side} {trade_symbol}"
        )


__all__ = [
    "AgentStrategy",
    "AgentStrategyConfig",
    "is_agent_strategy",
    "iter_agent_strategy_entries",
]
