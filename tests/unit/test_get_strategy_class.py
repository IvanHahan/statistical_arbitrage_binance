"""Tests for :func:`get_strategy_class` basket name resolution."""

from src.services.basket_strategy_service import BasketStrategyService
from src.strategies import get_strategy_class


def test_exact_basket_strategy_name_resolves():
    """Exact ``basket_strategy`` still resolves (backward compat)."""
    assert get_strategy_class("basket_strategy") is BasketStrategyService


def test_basket_strategy_prefix_names_resolve():
    """Each ``basket_strategy_<size>`` name resolves to ``BasketStrategyService``."""
    for name in (
        "basket_strategy_3",
        "basket_strategy_5",
        "basket_strategy_7",
        "basket_strategy_10",
    ):
        assert (
            get_strategy_class(name) is BasketStrategyService
        ), f"{name} should resolve to BasketStrategyService"
