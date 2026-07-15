"""Config + runner wiring for multiple basket strategy instances (ADR-017)."""

from pathlib import Path

from src.strategies import iter_basket_strategy_entries
from src.utils.config import Settings


def test_simulation_yaml_defines_multiple_basket_instances():
    config = Settings.from_yaml(Path("config/simulation.yaml"))
    names = [name for name, _ in iter_basket_strategy_entries(config.strategies)]
    assert names == [
        "basket_strategy_2",
        "basket_strategy_3",
        "basket_strategy_5",
        "basket_strategy_7",
        "basket_strategy_10",
    ]
    for name in names:
        assert name in config.basket_discoveries
        assert config.basket_discoveries[name].basket_size in (2, 3, 5, 7, 10)
