"""Static regression tests for the simulation YAMLs (T-035).

The simulation YAMLs (``config/simulation.yaml`` +
``config/simulation_multivariant.yaml``) carry STRATEGY + EXECUTION +
RISK knobs only. The exchange mode (testnet / live) and the
connection targets (DB / Redis / Telegram / Binance) come from the
per-image env file (``.env.testnet`` / ``.env.live``); the simulation
YAML must NOT override these.

Specifically, the YAMLs must NOT contain a top-level ``binance:``
block (the binance creds come from the env file) or a top-level
``redis:`` block (the redis host/port come from the env file). A
stray ``binance.mode`` in the YAML could override the per-image
``MODE`` env var; the ``Settings`` model validator (T-035) catches
this at runtime, but the static check here is the first line of
defence.

The test is parametrized over the two YAML files so a regression in
either is caught.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SIMULATION_YAMLS = [
    REPO_ROOT / "config" / "simulation.yaml",
    REPO_ROOT / "config" / "simulation_multivariant.yaml",
]


def _load_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())


@pytest.mark.parametrize("yaml_path", SIMULATION_YAMLS, ids=lambda p: p.name)
class TestSimulationYamlNoDeploymentOverrides:
    """The simulation YAML must not override deployment / connection
    settings (per T-035).
    """

    def test_no_top_level_binance_block(self, yaml_path: Path) -> None:
        """The per-image ``.env.testnet`` / ``.env.live`` carries the
        binance creds. A top-level ``binance:`` block in the YAML
        would silently override the env file (or be dead config that
        confuses readers). Either way, it must NOT be there.
        """
        data = _load_yaml(yaml_path)
        assert "binance" not in data, (
            f"{yaml_path.name} has a top-level `binance:` block. The "
            "binance creds come from the per-image env file "
            "(.env.testnet / .env.live); the simulation YAML carries "
            "strategy / execution / risk knobs only. Re-introducing "
            "the block silently overrides the env file. See T-035 + "
            "ADR-012 § D1."
        )

    def test_no_top_level_redis_block(self, yaml_path: Path) -> None:
        """The per-image ``.env.testnet`` / ``.env.live`` carries the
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
class TestSimulationYamlNoLegacyExpiryFactor:
    """T-037 / ADR-013 D2: the legacy ``expiry_factor`` knob is gone.

    The binding field is ``default_expiry_hours`` (absolute cap, default
    48h); ``expiry_factor`` was a multiplier on ``lookback_days`` that
    silently changed pair expiry when the analysis lookback was tuned.
    Re-introducing it requires a new ADR that supersedes ADR-013 D2.
    The ``discovery_engine:`` block is where it lived.
    """

    def test_no_expiry_factor_in_discovery_engine(self, yaml_path: Path) -> None:
        """Neither YAML may set ``discovery_engine.expiry_factor``."""
        data = _load_yaml(yaml_path)
        discovery = data.get("discovery_engine", {}) or {}
        assert "expiry_factor" not in discovery, (
            f"{yaml_path.name} sets `discovery_engine.expiry_factor`. "
            "T-037 / ADR-013 D2 removed the legacy `expiry_factor` "
            "formula. Use `discovery_engine.default_expiry_hours` "
            "(absolute cap, default 48h) instead. Re-introducing the "
            "field requires a new ADR that supersedes ADR-013 D2 "
            "(AGENTS.md anti-pattern block)."
        )

    def test_default_expiry_hours_is_48h(self, yaml_path: Path) -> None:
        """The in-repo simulation YAMLs must set
        ``discovery_engine.default_expiry_hours: 48`` (the binding
        default per ADR-013 D2)."""
        data = _load_yaml(yaml_path)
        discovery = data.get("discovery_engine", {}) or {}
        assert discovery.get("default_expiry_hours") == 48, (
            f"{yaml_path.name} must set `discovery_engine.default_expiry_hours: 48` "
            "(the binding default per T-037 / ADR-013 D2). Got "
            f"{discovery.get('default_expiry_hours')!r}."
        )
