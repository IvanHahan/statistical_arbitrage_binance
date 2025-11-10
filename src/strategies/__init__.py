"""Trading strategy implementations.

Strategies analyze market data and generate trading signals.
Each strategy implements the BaseStrategy interface and can be
configured independently via YAML configuration.

Available strategies:
    - PairsStrategy: Statistical arbitrage on correlated pairs
"""

from src.strategies.base_strategy import (
    BaseStrategy,
    PairLeg,
    PairSignalType,
    PairStrategySignal,
    SignalType,
    StrategySignal,
)
from src.strategies.pairs_trading import PairsStrategy

__all__ = [
    "BaseStrategy",
    "PairLeg",
    "PairSignalType",
    "PairStrategySignal",
    "SignalType",
    "StrategySignal",
    "PairsStrategy",
]
