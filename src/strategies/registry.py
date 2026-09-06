"""StrategyRegistry — operator discovery for Service- and Job-hosted strategies."""

from __future__ import annotations

from typing import Optional

from src.strategies.strategy import Strategy
from src.utils.logging import logger

_strategy_registry: Optional["StrategyRegistry"] = None


class StrategyRegistry:
    """Tracks :class:`Strategy` instances for Telegram / status UIs."""

    def __init__(self) -> None:
        self._strategies: dict[str, Strategy] = {}
        self._order: list[str] = []

    def register(self, strategy: Strategy) -> None:
        name = strategy.strategy_name
        if name in self._strategies:
            raise ValueError(f"Strategy {name!r} already registered")
        self._strategies[name] = strategy
        self._order.append(name)
        logger.debug("Strategy {} registered", name)

    def get(self, name: str) -> Strategy:
        if name not in self._strategies:
            raise KeyError(f"Strategy {name!r} not registered")
        return self._strategies[name]

    def get_optional(self, name: str) -> Strategy | None:
        return self._strategies.get(name)

    def all(self) -> dict[str, Strategy]:
        """Return strategies keyed by name in registration order."""
        return {name: self._strategies[name] for name in self._order}

    def __contains__(self, name: str) -> bool:
        return name in self._strategies

    def __len__(self) -> int:
        return len(self._strategies)


def get_strategy_registry() -> Optional[StrategyRegistry]:
    """Return the process-global :class:`StrategyRegistry` instance."""
    return _strategy_registry


def init_strategy_registry(registry: StrategyRegistry) -> None:
    """Bind the process-global strategy registry singleton."""
    global _strategy_registry
    _strategy_registry = registry


def reset_strategy_registry() -> None:
    """Clear the process-global strategy registry (tests / shutdown)."""
    global _strategy_registry
    _strategy_registry = None


__all__ = [
    "StrategyRegistry",
    "get_strategy_registry",
    "init_strategy_registry",
    "reset_strategy_registry",
]
