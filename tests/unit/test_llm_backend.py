"""Unit tests for the shared TradingAgents LLM backend resolver."""

from __future__ import annotations

import pytest

from src.agent_pipeline.llm_backend import (
    OPENCODE_ZEN_BASE_URL,
    OPENROUTER_BASE_URL,
    resolve_ranker_llm,
)

_LLM_ENV = (
    "TRADINGAGENTS_LLM_PROVIDER",
    "TRADINGAGENTS_LLM_BACKEND_URL",
    "TRADINGAGENTS_QUICK_THINK_LLM",
    "TRADINGAGENTS_DEEP_THINK_LLM",
    "OPENROUTER_API_KEY",
    "OPENAI_COMPATIBLE_API_KEY",
    "OPENAI_API_KEY",
)


@pytest.fixture
def clear_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _LLM_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.unit
def test_openrouter_ignores_opencode_key(
    clear_llm_env, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TRADINGAGENTS_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "zen-key")
    monkeypatch.setenv("TRADINGAGENTS_DEEP_THINK_LLM", "deepseek/deepseek-v4-pro-0813")
    monkeypatch.setenv(
        "TRADINGAGENTS_QUICK_THINK_LLM", "deepseek/deepseek-v4-flash-0731"
    )

    target = resolve_ranker_llm()

    assert target.provider == "openrouter"
    assert target.base_url == OPENROUTER_BASE_URL
    assert target.api_key == "or-key"
    assert target.model == "deepseek/deepseek-v4-flash-0731"
    assert target.litellm_model == "openrouter/deepseek/deepseek-v4-flash-0731"


@pytest.mark.unit
def test_openrouter_honors_explicit_backend_url(
    clear_llm_env, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TRADINGAGENTS_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("TRADINGAGENTS_LLM_BACKEND_URL", "https://openrouter.ai/api/v1/")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")

    target = resolve_ranker_llm(rank_model="deepseek/deepseek-v4-pro-0813")

    assert target.base_url == "https://openrouter.ai/api/v1"
    assert target.model == "deepseek/deepseek-v4-pro-0813"
    assert target.litellm_model == "openrouter/deepseek/deepseek-v4-pro-0813"


@pytest.mark.unit
def test_opencode_uses_compatible_key_not_openrouter(
    clear_llm_env, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TRADINGAGENTS_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("TRADINGAGENTS_LLM_BACKEND_URL", OPENCODE_ZEN_BASE_URL)
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "zen-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("TRADINGAGENTS_QUICK_THINK_LLM", "deepseek-v4-flash")

    target = resolve_ranker_llm()

    assert target.provider == "openai_compatible"
    assert target.base_url == OPENCODE_ZEN_BASE_URL
    assert target.api_key == "zen-key"
    assert target.model == "deepseek-v4-flash"
    assert target.litellm_model == "openai/deepseek-v4-flash"


@pytest.mark.unit
def test_openrouter_defaults_to_gpt6_luna(
    clear_llm_env, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TRADINGAGENTS_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")

    target = resolve_ranker_llm()

    assert target.model == "openai/gpt-6-luna"
    assert target.litellm_model == "openrouter/openai/gpt-6-luna"


@pytest.mark.unit
def test_unset_provider_with_backend_url_stays_opencode(
    clear_llm_env, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TRADINGAGENTS_LLM_BACKEND_URL", OPENCODE_ZEN_BASE_URL)
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "zen-key")

    target = resolve_ranker_llm()

    assert target.provider == "openai_compatible"
    assert target.api_key == "zen-key"
    assert target.model == "deepseek-v4-flash"
