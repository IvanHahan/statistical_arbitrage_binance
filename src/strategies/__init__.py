from typing import Optional, Type

from .base_strategy import BaseStrategy
from .basket_strategy import BasketStrategy
from .llm_strategy import LLMStrategy
from .pair_strategy import PairsStrategy
from .trend_strategy import TrendStrategy


def get_strategy_class(name: str) -> Optional[Type[BaseStrategy]]:
    if name == "pairs_strategy":
        return PairsStrategy
    # ADR-017 D1: recognize basket strategies by prefix (exact
    # ``basket_strategy`` for backward compat + ``basket_strategy_<size>``
    # for the multi-instance sizes).
    if name == "basket_strategy" or name.startswith("basket_strategy"):
        return BasketStrategy
    if name == "trend_strategy":
        return TrendStrategy
    if name == "llm_strategy":
        return LLMStrategy
    return None
