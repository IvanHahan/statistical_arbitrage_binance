"""``get_strategy_class`` recognizes basket strategies by prefix (ADR-017 D1).

The multi-instance basket model names instances ``basket_strategy_<size>``
(e.g. ``basket_strategy_3``). The recognizer matches the exact
``basket_strategy`` name (backward compat with single-instance configs) and
the ``basket_strategy_`` prefix (the multi-instance sizes).
"""

from __future__ import annotations

from src.strategies import get_strategy_class
from src.strategies.basket_strategy import BasketStrategy
from src.strategies.llm_strategy import LLMStrategy
from src.strategies.pair_strategy import PairsStrategy
from src.strategies.trend_strategy import TrendStrategy


def test_exact_basket_strategy_name_resolves():
    """Exact ``basket_strategy`` still resolves (backward compat)."""
    assert get_strategy_class("basket_strategy") is BasketStrategy


def test_basket_strategy_prefix_names_resolve():
    """Each ``basket_strategy_<size>`` name resolves to ``BasketStrategy``."""
    for name in (
        "basket_strategy_3",
        "basket_strategy_5",
        "basket_strategy_7",
        "basket_strategy_10",
    ):
        assert (
            get_strategy_class(name) is BasketStrategy
        ), f"{name} should resolve to BasketStrategy"


def test_other_strategies_still_resolve():
    """Non-basket strategies are unaffected."""
    assert get_strategy_class("pairs_strategy") is PairsStrategy
    assert get_strategy_class("trend_strategy") is TrendStrategy
    assert get_strategy_class("llm_strategy") is LLMStrategy


def test_unknown_strategy_returns_none():
    assert get_strategy_class("nonexistent_strategy") is None
