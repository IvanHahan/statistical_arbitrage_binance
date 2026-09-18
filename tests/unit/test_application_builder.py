"""Unit tests for ``build_service_registry``."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from src.services.application_builder import build_service_registry
from src.services.registry import ServiceRegistry
from src.utils.config import Settings


FOUR_INSTANCE_YAML = """
strategies:
  basket_strategy_3:
    zscore_entry: 2.0
  basket_strategy_5:
    zscore_entry: 2.0
basket_discoveries:
  basket_strategy_3:  {basket_size: 3,  universe: top100}
  basket_strategy_5:  {basket_size: 5,  universe: top40}
"""


def _settings() -> Settings:
    import tempfile
    from pathlib import Path

    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        f.write(FOUR_INSTANCE_YAML)
        path = Path(f.name)
    return Settings.from_yaml(path)


@pytest.fixture
def patched_infra():
    telegram = MagicMock(name="TelegramBotService")
    telegram.return_value.service_id = "telegram_bot"
    telegram.return_value.name = "Telegram Bot"
    telegram.return_value.manually_started = False
    telegram.return_value.dependencies = []
    telegram.return_value.snapshot.return_value = MagicMock(
        service_id="telegram_bot",
        name="Telegram Bot",
        state="STOPPED",
        last_error=None,
        started_at=None,
        manually_started=False,
    )

    notifier = MagicMock(name="TelegramNotifierService")
    notifier.return_value.service_id = "telegram_notifier"
    notifier.return_value.name = "Telegram Notifier"
    notifier.return_value.manually_started = False
    notifier.return_value.dependencies = []
    notifier.return_value.snapshot.return_value = MagicMock(
        service_id="telegram_notifier",
        name="Telegram Notifier",
        state="STOPPED",
        last_error=None,
        started_at=None,
        manually_started=False,
    )

    exchange_resources = MagicMock(name="ExchangeResources")
    exchange_resources.client = MagicMock(name="exchange_client")
    exchange_resources.feed = MagicMock(name="exchange_feed")
    exchange_resources.execution_engine = MagicMock(name="execution_engine")

    with (
        patch("src.services.application_builder.init_db", return_value=MagicMock()),
        patch("src.services.application_builder.init_redis", return_value=MagicMock()),
        patch(
            "src.services.application_builder.build_exchange_resources",
            return_value=exchange_resources,
        ),
        patch(
            "src.services.scheduler_service.ProcessPoolExecutor",
            MagicMock(),
        ),
        patch("src.services.application_builder.configure_portfolio"),
        patch(
            "src.services.telegram_bot_service.TelegramBotService",
            telegram,
        ),
        patch(
            "src.services.telegram_notifier_service.TelegramNotifierService",
            notifier,
        ),
    ):
        yield


def test_build_service_registry_returns_registry(patched_infra):
    registry = build_service_registry(_settings())
    assert isinstance(registry, ServiceRegistry)


def test_build_registers_infra_and_basket_strategies(patched_infra):
    registry = build_service_registry(_settings())
    for sid in (
        "postgres",
        "redis",
        "event_bus",
        "scheduler",
        "market_collector",
        "trading",
        "position_monitor",
        "basket_strategy_3",
        "basket_strategy_5",
    ):
        assert sid in registry


def test_build_registers_one_discovery_job_per_basket(patched_infra):
    registry = build_service_registry(_settings())
    scheduler = registry.get("scheduler")
    job_ids = {j.job_id for j in scheduler.jobs}
    assert "basket_discovery:basket_strategy_3" in job_ids
    assert "basket_discovery:basket_strategy_5" in job_ids


def test_build_binds_discovery_and_boots_paused(patched_infra):
    registry = build_service_registry(_settings())
    scheduler = registry.get("scheduler")
    strategy = registry.get("basket_strategy_3")
    assert strategy._discovery_job_id == "basket_discovery:basket_strategy_3"
    assert strategy._scheduler is scheduler
    discovery = next(
        j
        for j in scheduler.jobs
        if j.job_id == "basket_discovery:basket_strategy_3"
    )
    assert discovery.is_paused is True


AGENT_YAML = """
strategies:
  agent_crypto:
    profile: crypto_binance
    top_k: 2
    quant_style: volume
basket_discoveries: {}
"""


def _agent_settings() -> Settings:
    import tempfile
    from pathlib import Path

    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        f.write(AGENT_YAML)
        path = Path(f.name)
    return Settings.from_yaml(path)


def test_build_registers_agent_as_job_strategy_not_service(patched_infra):
    from src.strategies.registry import get_strategy_registry

    registry = build_service_registry(_agent_settings())
    strategies = get_strategy_registry()
    assert strategies is not None
    assert "agent_crypto" in strategies
    assert "agent_crypto" not in registry

    scheduler = registry.get("scheduler")
    job_ids = {j.job_id for j in scheduler.jobs}
    assert "agent:agent_crypto" in job_ids
    agent = strategies.get("agent_crypto")
    assert agent.is_paused
    assert not agent.is_running
