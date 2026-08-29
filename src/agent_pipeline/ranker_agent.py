"""NOOA CodeAct ranker agent with keyless web helpers (ADR-020)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, List

from nooa import Agent  # type: ignore[attr-defined]
from nooa.config.strategy_config import CodeActConfig  # type: ignore[import-untyped]
from nooa.decorators import strategy  # type: ignore[import-untyped]
from nooa.strategies import CodeActStrategy  # type: ignore[import-untyped]
from nooa.unifiedllm.registry import get_llm_client

from src.agent_pipeline.ranker_web import fetch_page_excerpt, search_web_summary
from src.agent_pipeline.schemas import AgentCandidate

if TYPE_CHECKING:
    from src.strategies.agent_strategy import AgentStrategyConfig

# Keep in sync with AgentStrategyConfig.rank_nooa_max_iterations default /
# config/default.yaml — CodeAct binds this at decorate-time.
_NOOA_MAX_ITERATIONS = 20


@dataclass
class RankerAgentTrace:
    web_search_calls: int = 0
    page_fetch_calls: int = 0
    ranked_tickers: List[str] = field(default_factory=list)

    @property
    def used_web_search(self) -> bool:
        return self.web_search_calls > 0 or self.page_fetch_calls > 0


def build_nooa_llm(config: "AgentStrategyConfig") -> Any:
    """LiteLLM client for Zen / OpenAI-compatible ranker backend."""
    base_url = os.environ.get("TRADINGAGENTS_LLM_BACKEND_URL", "").rstrip("/")
    api_key = (
        os.environ.get("OPENAI_COMPATIBLE_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    )
    model = _resolve_nooa_model(config)
    if base_url:
        llm = get_llm_client(
            f"openai/{model}",
            api_base=base_url,
            api_key=api_key,
            temperature=0.2,
            drop_params=True,
        )
    else:
        llm = get_llm_client(
            f"openai/{model}",
            api_key=api_key,
            temperature=0.2,
            drop_params=True,
        )
    # Zen rejects Anthropic-style cache_control markers NOOA injects by default.
    llm.cache_control_injection_points = []
    return llm


def _resolve_nooa_model(config: "AgentStrategyConfig") -> str:
    if config.rank_model.strip():
        return config.rank_model.strip()
    return (
        os.environ.get("TRADINGAGENTS_QUICK_THINK_LLM")
        or os.environ.get("TRADINGAGENTS_DEEP_THINK_LLM")
        or "deepseek-v4-flash"
    )


def _candidate_table(candidates: List[AgentCandidate]) -> str:
    rows = []
    for c in candidates:
        vol = c.extras.get("quote_volume", "n/a")
        chg = c.extras.get("price_change_percent", "n/a")
        rows.append(
            f"- {c.yahoo_ticker} | binance={c.binance_symbol or 'n/a'} | "
            f"score={c.score:.2f} | vol={vol} | chg={chg}% | {c.reason}"
        )
    return "\n".join(rows)


class AgentRankerAgent(Agent):
    """Small CodeAct agent: quant table + optional web research → ranked tickers."""

    def __init__(
        self,
        *,
        candidates: List[AgentCandidate],
        pick_n: int,
        trace: RankerAgentTrace,
        llm: Any,
        max_iterations: int = _NOOA_MAX_ITERATIONS,
    ) -> None:
        super().__init__(llm=llm)
        self.candidates = candidates
        self.pick_n = pick_n
        self.max_iterations = max(4, max_iterations)
        self.allowed_tickers = [c.yahoo_ticker for c in candidates]
        self.candidate_table = _candidate_table(candidates)
        self._trace = trace

    def search_web(self, query: str) -> str:
        """Search the web for recent news/sentiment about a ticker or topic."""
        self._trace.web_search_calls += 1
        return search_web_summary(query)

    def fetch_page(self, url: str, max_chars: int = 2500) -> str:
        """Fetch readable text from a public http(s) URL."""
        self._trace.page_fetch_calls += 1
        return fetch_page_excerpt(url, max_chars=max_chars)

    @strategy(  # type: ignore[misc]
        CodeActStrategy(
            config=CodeActConfig(
                max_iterations=_NOOA_MAX_ITERATIONS,
                max_retries=2,
                max_consecutive_text_only=4,
            )
        )
    )
    async def rank_tickers(self) -> List[str]:  # type: ignore[empty-body]
        """Rank tickers for multi-day swing research (not scalping).

        Review self.candidate_table, self.allowed_tickers, and self.pick_n.
        Call self.search_web at most a few times for the most promising names.
        Optionally self.fetch_page on one result URL.
        Then return exactly self.pick_n yahoo tickers from self.allowed_tickers,
        best first. Prefer finishing early over exhaustive research.
        """
        ...


async def rank_with_nooa_agent(
    candidates: List[AgentCandidate],
    pick_n: int,
    config: "AgentStrategyConfig",
) -> tuple[List[str], RankerAgentTrace]:
    """Run the NOOA CodeAct ranker; returns (yahoo_tickers, trace)."""
    trace = RankerAgentTrace()
    llm = build_nooa_llm(config)
    agent = AgentRankerAgent(
        candidates=candidates,
        pick_n=pick_n,
        trace=trace,
        llm=llm,
        max_iterations=config.rank_nooa_max_iterations,
    )
    ranked = await agent.rank_tickers()
    tickers = [str(t).strip() for t in ranked if str(t).strip()]
    trace.ranked_tickers = tickers
    return tickers, trace


__all__ = [
    "AgentRankerAgent",
    "RankerAgentTrace",
    "build_nooa_llm",
    "rank_with_nooa_agent",
]
