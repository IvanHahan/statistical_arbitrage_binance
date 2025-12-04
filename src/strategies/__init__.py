from .base_strategy import BaseStrategy
from .llm_strategy import LLMStrategy
from .multivariant_strategy import MultivariantStrategy
from .pair_strategy import PairsStrategy
from .trend_strategy import TrendStrategy


def get_strategy_class(name: str) -> BaseStrategy | None:
    if name == "pairs_strategy":
        return PairsStrategy
    if name == "multivariant_strategy":
        return MultivariantStrategy
    if name == "trend_strategy":
        return TrendStrategy
    if name == "llm_strategy":
        return LLMStrategy
    return None
