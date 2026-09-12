"""Static regression tests for the simulation YAMLs (T-035).

The exchange YAMLs (``config/binance.yaml``, ``config/ibkr.yaml``) carry STRATEGY + EXECUTION +
RISK knobs only. The exchange mode (testnet / live) and the
connection targets (DB / Redis / Telegram / Binance) come from the
per-image env file (``.env.binance-testnet`` / ``.env.binance-live``); the simulation
YAML must NOT override these.

Specifically, the YAMLs must NOT contain a top-level ``binance:``
block (the binance creds come from the env file) or a top-level
``redis:`` block (the redis host/port come from the env file). A
stray ``binance.mode`` in the YAML could override the per-image
``MODE`` env var; the ``Settings`` model validator (T-035) catches
this at runtime, but the static check here is the first line of
defence.

The test is parametrized over the default YAML so a regression is caught.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SIMULATION_YAMLS = [
    REPO_ROOT / "config" / "binance.yaml",
    REPO_ROOT / "config" / "ibkr.yaml",
]


def _load_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())


@pytest.mark.parametrize("yaml_path", SIMULATION_YAMLS, ids=lambda p: p.name)
class TestSimulationYamlNoDeploymentOverrides:
    """The simulation YAML must not override deployment / connection
    settings (per T-035).
    """

    def test_no_top_level_binance_block(self, yaml_path: Path) -> None:
        """The per-image ``.env.binance-testnet`` / ``.env.binance-live`` carries the
        binance creds. A top-level ``binance:`` block in the YAML
        would silently override the env file (or be dead config that
        confuses readers). Either way, it must NOT be there.
        """
        data = _load_yaml(yaml_path)
        assert "binance" not in data, (
            f"{yaml_path.name} has a top-level `binance:` block. The "
            "binance creds come from the per-image env file "
            "(.env.binance-testnet / .env.binance-live); the simulation YAML carries "
            "strategy / execution / risk knobs only. Re-introducing "
            "the block silently overrides the env file. See T-035 + "
            "ADR-012 § D1."
        )

    def test_no_top_level_redis_block(self, yaml_path: Path) -> None:
        """The per-image ``.env.binance-testnet`` / ``.env.binance-live`` carries the
        redis host/port. A top-level ``redis:`` block in the YAML
        would silently override the env file. It must NOT be there.
        """
        data = _load_yaml(yaml_path)
        assert "redis" not in data, (
            f"{yaml_path.name} has a top-level `redis:` block. The "
            "redis host/port come from the per-image env file; the "
            "simulation YAML carries strategy / execution / risk "
            "knobs only. Re-introducing the block silently overrides "
            "the env file. See T-035 + ADR-012 § D1."
        )

    def test_no_top_level_database_block(self, yaml_path: Path) -> None:
        """Defensive: the per-image env file carries the DB host/port
        too. A top-level ``database:`` block in the YAML would
        silently override it. Catch the regression if a future
        contributor adds the block.
        """
        data = _load_yaml(yaml_path)
        assert "database" not in data, (
            f"{yaml_path.name} has a top-level `database:` block. The "
            "DB host/port come from the per-image env file; the "
            "simulation YAML carries strategy / execution / risk "
            "knobs only. See T-035 + ADR-012 § D1."
        )

    def test_no_top_level_telegram_block(self, yaml_path: Path) -> None:
        """Defensive: the per-image env file carries the Telegram
        creds. Catch the regression if a future contributor adds
        the block.
        """
        data = _load_yaml(yaml_path)
        assert "telegram" not in data, (
            f"{yaml_path.name} has a top-level `telegram:` block. The "
            "Telegram creds come from the per-image env file; the "
            "simulation YAML carries strategy / execution / risk "
            "knobs only. See T-035 + ADR-012 § D1."
        )


@pytest.mark.parametrize("yaml_path", SIMULATION_YAMLS, ids=lambda p: p.name)
class TestSimulationYamlNoLegacyDiscoveryEngine:
    """The legacy ``discovery_engine:`` top-level block is gone (T-037 / ADR-013 D2).

    Basket discovery is now configured under ``basket_discoveries:`` per
    ADR-017 D4; ``discovery_engine`` is dead config that breaks startup.
    """

    def test_no_top_level_discovery_engine_block(self, yaml_path: Path) -> None:
        """Neither YAML may contain a top-level ``discovery_engine:`` block."""
        data = _load_yaml(yaml_path)
        assert "discovery_engine" not in data, (
            f"{yaml_path.name} has a top-level `discovery_engine:` block. "
            "Pair discovery is removed; use `basket_discoveries:` per ADR-017 D4."
        )

    def test_basket_discoveries_no_expiry_factor(self, yaml_path: Path) -> None:
        """``basket_discoveries`` entries must not use the legacy ``expiry_factor``."""
        data = _load_yaml(yaml_path)
        basket_discoveries = data.get("basket_discoveries") or {}
        for name, cfg in basket_discoveries.items():
            assert "expiry_factor" not in (cfg or {}), (
                f"{yaml_path.name} / {name} sets `expiry_factor`. "
                "T-037 / ADR-013 D2 removed the legacy `expiry_factor` formula; "
                "use `expiry_multiplier` and `max_expiry_hours` instead."
            )

    def test_basket_discoveries_have_max_expiry_hours(self, yaml_path: Path) -> None:
        """``basket_discoveries`` entries should set a finite ``max_expiry_hours``."""
        data = _load_yaml(yaml_path)
        basket_discoveries = data.get("basket_discoveries") or {}
        for name, cfg in basket_discoveries.items():
            assert cfg.get("max_expiry_hours") is not None, (
                f"{yaml_path.name} / {name} must set `max_expiry_hours`."
            )
