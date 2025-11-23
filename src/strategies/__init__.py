from .base_strategy import BaseStrategy
from .multivariant_strategy import MultivariantStrategy
from .pair_strategy import PairsStrategy


def get_strategy_class(name: str) -> BaseStrategy | None:
    if name == "pairs_strategy":
        return PairsStrategy
    if name == "multivariant_strategy":
        return MultivariantStrategy
    return None
