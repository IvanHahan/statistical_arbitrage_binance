from .base_strategy import BaseStrategy
from .pair_strategy import PairsStrategy


def get_strategy_class(name: str) -> BaseStrategy | None:
    if name == "pairs_strategy":
        return PairsStrategy
    return None
