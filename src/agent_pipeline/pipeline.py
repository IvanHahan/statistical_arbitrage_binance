"""TradingAgents screener/analyzer pipeline (ADR-020)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.agent_pipeline.schemas import AgentCandidate, AgentDecisionPayload
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig

AssetType = Literal["crypto", "stock"]
TradingAgentsAnalyst = Literal["market", "social", "news", "fundamentals"]

_VALID_ANALYSTS = frozenset({"market", "social", "news", "fundamentals"})
_DEFAULT_ANALYSTS: tuple[TradingAgentsAnalyst, ...] = (
    "market",
    "news",
    "fundamentals",
)


def _parse_analyst_list(value: object) -> list[str]:
    """Parse YAML list or comma-separated env string."""
    if value is None:
        return list(_DEFAULT_ANALYSTS)
    if isinstance(value, str):
        parts = [p.strip().lower() for p in value.split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        parts = [str(p).strip().lower() for p in value if str(p).strip()]
    else:
        raise ValueError(
            f"analysts must be a list or comma-separated string, "
            f"got {type(value)!r}"
        )
    if not parts:
        raise ValueError("analysts must not be empty")
    unknown = [p for p in parts if p not in _VALID_ANALYSTS]
    if unknown:
        raise ValueError(
            f"Unknown TradingAgents analyst(s): {unknown}; "
            f"valid: {sorted(_VALID_ANALYSTS)}"
        )
    seen: set[str] = set()
    out: list[str] = []
    for part in parts:
        if part not in seen:
            seen.add(part)
            out.append(part)
    return out


class TradingAgentsPipelineConfig(BaseSettings):
    """Configuration for :class:`TradingAgentsPipeline`.

    Env-var binding (prefix ``TRADING_AGENTS_``):

    - ``TRADING_AGENTS_ANALYSTS`` — comma-separated analyst keys
      (``market``, ``social``, ``news``, ``fundamentals``). Default omits
      ``social`` (StockTwits/Reddit fail on datacenter VPS IPs).
    """

    model_config = SettingsConfigDict(
        env_prefix="TRADING_AGENTS_",
        env_file=".env",
        extra="ignore",
    )

    analysts: list[TradingAgentsAnalyst] = Field(
        default_factory=lambda: list(_DEFAULT_ANALYSTS),
        description="TradingAgents graph analysts passed to ``selected_analysts``.",
    )

    @field_validator("analysts", mode="before")
    @classmethod
    def _coerce_analysts(cls, value: object) -> list[str]:
        return _parse_analyst_list(value)

    @classmethod
    def parse_analysts(cls, value: object) -> list[str]:
        """Shared parser for strategy-level YAML overrides."""
        return _parse_analyst_list(value)


class TradingAgentsPipeline:
    """Runs TradingAgents analysis for agent screener candidates."""

    def __init__(self, config: Optional[TradingAgentsPipelineConfig] = None) -> None:
        self.config = config or TradingAgentsPipelineConfig()
        self._graph_by_analysts: dict[tuple[str, ...], Any] = {}

    def reset_graphs_for_tests(self) -> None:
        """Clear cached graphs (unit tests only)."""
        self._graph_by_analysts.clear()

    def resolve_analysts(
        self,
        strategy_config: Optional["AgentStrategyConfig"] = None,
    ) -> tuple[str, ...]:
        """Strategy YAML override, else ``self.config``."""
        if strategy_config is not None and strategy_config.analysts:
            return tuple(strategy_config.analysts)
        return tuple(self.config.analysts)

    def _get_graph(self, selected_analysts: tuple[str, ...]) -> Any:
        cached = self._graph_by_analysts.get(selected_analysts)
        if cached is not None:
            return cached

        from tradingagents.default_config import (  # type: ignore[import-not-found]
            DEFAULT_CONFIG,
        )
        from tradingagents.graph import (  # type: ignore[import-not-found]
            trading_graph as _tg,
        )

        graph = _tg.TradingAgentsGraph(
            debug=False,
            config=DEFAULT_CONFIG.copy(),
            selected_analysts=selected_analysts,
        )
        from src.agent_pipeline.llm_backend import cap_trading_agents_llms

        output_cap = cap_trading_agents_llms(graph)
        self._graph_by_analysts[selected_analysts] = graph
        logger.info(
            "TradingAgentsGraph initialized (analysts={} max_tokens={})",
            ",".join(selected_analysts),
            output_cap if output_cap is not None else "unset",
        )
        return graph

    def analyze_candidate_sync(
        self,
        *,
        strategy_name: str,
        candidate: AgentCandidate,
        asset_type: AssetType,
        analysis_date: Optional[str] = None,
        strategy_config: Optional["AgentStrategyConfig"] = None,
    ) -> AgentDecisionPayload:
        """Run TradingAgents for one candidate (blocking)."""
        from src.agent_pipeline.analyzer import normalize_action

        date_str = analysis_date or datetime.now(UTC).strftime("%Y-%m-%d")
        yahoo = candidate.yahoo_ticker.strip()
        extras: dict[str, Any] = {}
        analysts = self.resolve_analysts(strategy_config)
        try:
            graph = self._get_graph(analysts)
            _, decision = graph.propagate(yahoo, date_str, asset_type=asset_type)
            action, rating, summary = normalize_action(decision)
        except Exception as exc:
            logger.exception("propagate failed for {}", yahoo)
            action, rating = "Hold", "Hold"
            err_name = type(exc).__name__
            err_detail = str(exc).strip().replace("\n", " ")[:300]
            summary = (
                f"analysis failed ({err_name}): {err_detail}"
                if err_detail
                else f"analysis failed ({err_name})"
            )
            extras["analysis_failed"] = True
            extras["error_type"] = err_name

        action_lit: Literal["Buy", "Hold", "Sell"]
        if action == "Buy":
            action_lit = "Buy"
        elif action == "Sell":
            action_lit = "Sell"
        else:
            action_lit = "Hold"

        return AgentDecisionPayload(
            strategy_name=strategy_name,
            yahoo_ticker=yahoo,
            binance_symbol=candidate.binance_symbol,
            execution_symbol=candidate.execution_symbol,
            analysis_date=date_str,
            rating=rating,
            action=action_lit,
            summary=summary,
            extras=extras,
        )


__all__ = [
    "AssetType",
    "TradingAgentsAnalyst",
    "TradingAgentsPipeline",
    "TradingAgentsPipelineConfig",
]
