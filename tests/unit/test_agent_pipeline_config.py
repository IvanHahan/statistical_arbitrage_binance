"""Unit tests for TradingAgents pipeline (analysts config)."""

from __future__ import annotations

import pytest

from src.agent_pipeline.pipeline import (
    TradingAgentsPipeline,
    TradingAgentsPipelineConfig,
)
from src.strategies.agent_strategy import AgentStrategyConfig
from src.utils.config import Settings


@pytest.mark.unit
def test_trading_agents_pipeline_config_parses_comma_env_string():
    cfg = TradingAgentsPipelineConfig(analysts="market,news,fundamentals")
    assert cfg.analysts == ["market", "news", "fundamentals"]


@pytest.mark.unit
def test_trading_agents_pipeline_config_rejects_unknown_analyst():
    with pytest.raises(ValueError, match="Unknown"):
        TradingAgentsPipelineConfig(analysts="market,reddit")


@pytest.mark.unit
def test_resolve_analysts_prefers_strategy_override():
    pipeline = TradingAgentsPipeline()
    strategy = AgentStrategyConfig(
        analysts=["market", "social", "news", "fundamentals"]
    )
    assert pipeline.resolve_analysts(strategy) == (
        "market",
        "social",
        "news",
        "fundamentals",
    )


@pytest.mark.unit
def test_resolve_analysts_uses_pipeline_config():
    pipeline = TradingAgentsPipeline(
        TradingAgentsPipelineConfig(analysts=["market", "news"])
    )
    assert pipeline.resolve_analysts() == ("market", "news")


@pytest.mark.unit
def test_settings_agent_block():
    settings = Settings(agent=TradingAgentsPipelineConfig(analysts=["market"]))
    assert settings.agent.analysts == ["market"]
