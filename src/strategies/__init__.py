from typing import Iterator, Optional, Type, Tuple, Any

from .agent_strategy import (
    AgentStrategy,
    AgentStrategyConfig,
    is_agent_strategy,
    iter_agent_strategy_entries,
)
from .continuous_strategy import ContinuousStrategy
from .job_strategy import JobStrategy
from .llm_strategy import LLMStrategy
from .registry import (
    StrategyRegistry,
    get_strategy_registry,
    init_strategy_registry,
    reset_strategy_registry,
)
from .strategy import Strategy
from .trend_strategy import TrendStrategy


def is_basket_strategy(name: str) -> bool:
    """Return True for basket strategy instance names (ADR-017)."""
    return name == "basket_strategy" or name.startswith("basket_strategy_")


def iter_basket_strategy_entries(
    strategies: dict[str, Any],
) -> Iterator[Tuple[str, Any]]:
    """Yield ``(name, config)`` for each basket instance in YAML ``strategies:``."""
    for name, config in strategies.items():
        if is_basket_strategy(name):
            yield name, config


def get_strategy_class(name: str) -> Optional[Type[ContinuousStrategy]]:
    if is_basket_strategy(name):
        from src.services.basket_strategy_service import BasketStrategyService

        return BasketStrategyService
    if is_agent_strategy(name):
        # Agent is JobStrategy-hosted; builder constructs AgentStrategy directly.
        return None
    if name == "trend_strategy":
        return TrendStrategy
    if name == "llm_strategy":
        return LLMStrategy
    return None


__all__ = [
    "AgentStrategy",
    "AgentStrategyConfig",
    "ContinuousStrategy",
    "JobStrategy",
    "LLMStrategy",
    "Strategy",
    "StrategyRegistry",
    "TrendStrategy",
    "get_strategy_class",
    "get_strategy_registry",
    "init_strategy_registry",
    "is_agent_strategy",
    "is_basket_strategy",
    "iter_agent_strategy_entries",
    "iter_basket_strategy_entries",
    "reset_strategy_registry",
]
