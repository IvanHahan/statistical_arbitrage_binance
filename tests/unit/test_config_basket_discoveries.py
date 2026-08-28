"""``Settings`` parses the per-name ``basket_discoveries`` config (ADR-017 D4).

ADR-017 replaces the single ``basket_discovery: BasketDiscoveryConfig`` field
with ``basket_discoveries: Dict[str, BasketDiscoveryConfig]`` keyed by
strategy name, and recognizes ``basket_strategy_*`` strategy keys by prefix.
This file pins the parsing + the defaults.
"""

from __future__ import annotations

from pathlib import Path

from src.basket_discovery.models import BasketDiscoveryConfig
from src.services.basket_strategy_service import BasketStrategyConfig
from src.strategies.agent_strategy import AgentStrategyConfig
from src.utils.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_default_settings_have_no_basket_strategy_seed():
    """The default ``Settings()`` no longer seeds a ``basket_strategy``
    instance — multi-instance is declare-explicit (ADR-017)."""
    s = Settings()
    assert "basket_strategy" not in s.strategies
    assert s.basket_discoveries == {}


def test_from_yaml_parses_basket_discoveries_block(tmp_path):
    """A ``basket_discoveries:`` block parses into a dict of
    ``BasketDiscoveryConfig`` keyed by strategy name, each carrying its
    own ``basket_size`` + ``universe``."""
    yaml_path = tmp_path / "sim.yaml"
    yaml_path.write_text(
        """
strategies:
  basket_strategy_3:
    zscore_entry: 2.0
  basket_strategy_5:
    zscore_entry: 2.0
basket_discoveries:
  basket_strategy_3:
    basket_size: 3
    universe: top100
  basket_strategy_5:
    basket_size: 5
    universe: top40
"""
    )
    s = Settings.from_yaml(yaml_path)

    # strategies recognized by prefix → BasketStrategyConfig
    assert isinstance(s.strategies["basket_strategy_3"], BasketStrategyConfig)
    assert isinstance(s.strategies["basket_strategy_5"], BasketStrategyConfig)

    # basket_discoveries parsed into BasketDiscoveryConfig keyed by name
    assert set(s.basket_discoveries.keys()) == {
        "basket_strategy_3",
        "basket_strategy_5",
    }
    assert isinstance(s.basket_discoveries["basket_strategy_3"], BasketDiscoveryConfig)
    assert s.basket_discoveries["basket_strategy_3"].basket_size == 3
    assert s.basket_discoveries["basket_strategy_5"].basket_size == 5
    assert s.basket_discoveries["basket_strategy_5"].universe == "top40"


def test_from_yaml_keeps_exact_basket_strategy_name(tmp_path):
    """The exact ``basket_strategy`` name still parses (backward compat)."""
    yaml_path = tmp_path / "sim.yaml"
    yaml_path.write_text(
        """
strategies:
  basket_strategy:
    zscore_entry: 2.0
basket_discoveries:
  basket_strategy:
    basket_size: 3
"""
    )
    s = Settings.from_yaml(yaml_path)
    assert isinstance(s.strategies["basket_strategy"], BasketStrategyConfig)
    assert s.basket_discoveries["basket_strategy"].basket_size == 3


def test_default_yaml_parses_basket_instances():
    """The in-repo ``config/default.yaml`` parses basket instances with
    matching discovery configs."""
    s = Settings.from_yaml(REPO_ROOT / "config" / "default.yaml")
    for size in (2, 3, 5, 7, 10):
        name = f"basket_strategy_{size}"
        assert name in s.strategies, f"{name} missing from strategies"
        assert isinstance(s.strategies[name], BasketStrategyConfig)
        assert name in s.basket_discoveries, f"{name} missing from basket_discoveries"
        assert s.basket_discoveries[name].basket_size == size


def test_default_yaml_parses_agent_strategies():
    """``config/default.yaml`` includes ADR-020 agent strategy instances."""
    s = Settings.from_yaml(REPO_ROOT / "config" / "default.yaml")
    assert isinstance(s.strategies["agent_crypto"], AgentStrategyConfig)
    assert s.strategies["agent_crypto"].position_budget_size == 2000.0
    assert isinstance(s.strategies["agent_equity"], AgentStrategyConfig)
