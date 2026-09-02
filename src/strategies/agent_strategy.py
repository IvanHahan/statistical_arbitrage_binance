"""Event-driven AgentStrategy — TradingAgents policy layer (ADR-020).

Listens to ``AGENT_DECISIONS`` only (no ``MARKET_TICK``). Protective exits
remain on :class:`~src.services.position_monitor_service.PositionMonitorService`.
"""

from __future__ import annotations

from typing import Any, Dict, Iterator, List, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from src.agent_pipeline.pipeline import TradingAgentsPipelineConfig

from src.agent_pipeline.schemas import AgentDecisionPayload
from src.agent_pipeline.symbol_map import resolve_binance_symbol
from src.data_operations.positions import PositionCRUD
from src.domain import Signal, TradeLeg
from src.services.event_bus import EventType, get_bus
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.service import RedisEventBusService
from src.strategies.base_strategy import BaseStrategy
from src.utils.alerts import publish_alert
from src.utils.logging import logger


class AgentStrategyConfig(BaseModel):
    """Configuration for an AgentStrategy instance."""

    profile: Literal[
        "crypto_binance", "equity_yahoo", "futures_ibkr"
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
    max_holding_period: Optional[float] = None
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
        description="IBKR scanner instrument filter.",
    )
    scanner_location_code: str = Field(
        default="",
        description="Optional IBKR scanner locationCode.",
    )
    scanner_max_rows: int = Field(
        default=300,
        ge=1,
        description="Max scanner rows for IBKR agent/basket universe.",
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


class AgentStrategy(BaseStrategy):
    """Policy layer: agent decisions → optional ``TRADE_SIGNAL``."""

    strategy_name = "agent_strategy"

    def __init__(
        self,
        config: AgentStrategyConfig,
        position_crud: PositionCRUD,
        *,
        event_bus_service: Optional[RedisEventBusService] = None,
        db_pool: Optional[Any] = None,
        strategy_name: Optional[str] = None,
    ) -> None:
        super().__init__(strategy_name=strategy_name)
        self.config = config
        self.position_crud = position_crud
        self._event_bus_service = event_bus_service
        self._db_pool = db_pool
        self._listeners: list[Listener] = []

    async def on_start(self) -> None:
        """Registry start path — same as operator start_listening."""
        self.start_listening()

    async def on_stop(self) -> None:
        self.stop_listening()

    def start_listening(self) -> None:
        """Arm full mode and subscribe to agent decisions (Telegram path)."""
        if self._event_bus_service and not self._listeners:
            self._listeners.append(
                self._event_bus_service.add_listener(
                    self.name,
                    EventType.AGENT_DECISIONS,
                    self._on_agent_decision_event,
                )
            )
        self._mark_running_full()
        logger.info(f"{self.strategy_name} listening for agent decisions")

    def stop_listening(self) -> None:
        if self._event_bus_service:
            for listener in self._listeners:
                self._event_bus_service.remove_listener(listener)
        self._listeners.clear()
        self._mark_stopped()
        logger.info(f"{self.strategy_name} stopped")

    async def _on_agent_decision_event(self, payload: dict) -> None:
        if not self.is_running:
            return
        try:
            decision = AgentDecisionPayload.model_validate(payload)
        except Exception:
            logger.exception(
                f"{self.strategy_name}: invalid AGENT_DECISIONS payload"
            )
            return
        if decision.strategy_name != self.strategy_name:
            return
        await self.handle_decision(decision)

    async def handle_decision(self, decision: AgentDecisionPayload) -> None:
        """Apply policy gates and optionally emit a trade signal."""
        if decision.extras.get("analysis_failed"):
            await publish_alert(
                f"Agent {self.strategy_name}: analysis FAILED for "
                f"{decision.yahoo_ticker}\n{decision.summary[:500]}",
                level="warning",
            )
            return

        if self.config.profile == "futures_ibkr":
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

        action = decision.action
        if action == "Hold" or action not in self.config.trade_actions:
            await publish_alert(
                f"Agent {self.strategy_name}: {decision.yahoo_ticker} "
                f"→ {action} (no trade)\n{decision.summary[:400]}",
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

        # Same-symbol guard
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
            "summary": decision.summary[:2000],
            "analysis_date": decision.analysis_date,
            "source": "tradingagents",
        }
        if decision.execution_symbol:
            metadata["execution_symbol"] = decision.execution_symbol
        if self.config.stop_loss_pct is not None:
            metadata["stop_loss_pct"] = self.config.stop_loss_pct
        if self.config.max_holding_period is not None:
            metadata["max_holding_period"] = self.config.max_holding_period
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
