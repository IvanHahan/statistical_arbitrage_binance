"""Unit tests for StrategyRegistry (ADR-025)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.strategies.registry import (
    StrategyRegistry,
    get_strategy_registry,
    init_strategy_registry,
    reset_strategy_registry,
)


@pytest.fixture(autouse=True)
def _reset_registry():
    reset_strategy_registry()
    yield
    reset_strategy_registry()


@pytest.mark.unit
def test_register_and_get():
    registry = StrategyRegistry()
    strat = MagicMock()
    strat.strategy_name = "agent_crypto"
    registry.register(strat)
    assert registry.get("agent_crypto") is strat
    assert registry.all() == {"agent_crypto": strat}


@pytest.mark.unit
def test_duplicate_register_raises():
    registry = StrategyRegistry()
    strat = MagicMock()
    strat.strategy_name = "x"
    registry.register(strat)
    with pytest.raises(ValueError, match="already registered"):
        registry.register(strat)


@pytest.mark.unit
def test_process_singleton():
    registry = StrategyRegistry()
    init_strategy_registry(registry)
    assert get_strategy_registry() is registry
