from .base_strategy import BaseStrategy
from .basket_strategy import BasketStrategy
from .llm_strategy import LLMStrategy
from .pair_strategy import PairsStrategy
from .trend_strategy import TrendStrategy


def get_strategy_class(name: str) -> BaseStrategy | None:
    if name == "pairs_strategy":
        return PairsStrategy
    if name == "basket_strategy":
        return BasketStrategy
    if name == "trend_strategy":
        return TrendStrategy
    if name == "llm_strategy":
        return LLMStrategy
    return None
