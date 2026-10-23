"""Shared TradingAgents LLM endpoint for the analyzer env and the NOOA ranker.

TradingAgents reads ``TRADINGAGENTS_LLM_*`` itself. The ranker does not, so
this module is its view of the same contract. Both backends stay supported:

- ``openrouter`` — ``OPENROUTER_API_KEY``. Base URL defaults to
  ``https://openrouter.ai/api/v1`` when ``TRADINGAGENTS_LLM_BACKEND_URL``
  is unset. Model ids are OpenRouter slugs (``deepseek/deepseek-v4-pro-0813``).
- ``openai_compatible`` — ``OPENAI_COMPATIBLE_API_KEY`` plus an explicit
  ``TRADINGAGENTS_LLM_BACKEND_URL`` (OpenCode Zen: ``https://opencode.ai/zen/v1``).
  Model ids are the endpoint's own names (``deepseek-v4-pro``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENCODE_ZEN_BASE_URL = "https://opencode.ai/zen/v1"

_OPENROUTER_DEFAULT_MODEL = "deepseek/deepseek-v4-flash-0731"
_OPENCODE_DEFAULT_MODEL = "deepseek-v4-flash"


@dataclass(frozen=True)
class RankerLlmTarget:
    """LiteLLM target for the NOOA ranker."""

    provider: str
    model: str
    base_url: str
    api_key: str
    litellm_model: str

    @property
    def api_key_set(self) -> bool:
        return bool(self.api_key)


def resolve_ranker_llm(*, rank_model: str = "") -> RankerLlmTarget:
    """Resolve provider, model, base URL, and key from the process env."""
    provider = _provider()
    model = _model(provider, rank_model)
    return RankerLlmTarget(
        provider=provider,
        model=model,
        base_url=_base_url(provider),
        api_key=_api_key(provider),
        litellm_model=_litellm_model(provider, model),
    )


def _provider() -> str:
    raw = (os.environ.get("TRADINGAGENTS_LLM_PROVIDER") or "").strip().lower()
    if raw:
        return raw
    if (os.environ.get("TRADINGAGENTS_LLM_BACKEND_URL") or "").strip():
        return "openai_compatible"
    if (os.environ.get("OPENROUTER_API_KEY") or "").strip():
        return "openrouter"
    return "openai"


def _base_url(provider: str) -> str:
    explicit = (
        (os.environ.get("TRADINGAGENTS_LLM_BACKEND_URL") or "").strip().rstrip("/")
    )
    if explicit:
        return explicit
    if provider == "openrouter":
        return OPENROUTER_BASE_URL
    return ""


def _api_key(provider: str) -> str:
    names: tuple[str, ...]
    if provider == "openrouter":
        names = ("OPENROUTER_API_KEY",)
    elif provider == "openai_compatible":
        names = ("OPENAI_COMPATIBLE_API_KEY", "OPENAI_API_KEY")
    elif provider == "openai":
        names = ("OPENAI_API_KEY",)
    else:
        names = ("OPENAI_API_KEY", "OPENAI_COMPATIBLE_API_KEY", "OPENROUTER_API_KEY")
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def _model(provider: str, rank_model: str) -> str:
    override = rank_model.strip()
    if override:
        return override
    for name in ("TRADINGAGENTS_QUICK_THINK_LLM", "TRADINGAGENTS_DEEP_THINK_LLM"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    if provider == "openrouter":
        return _OPENROUTER_DEFAULT_MODEL
    return _OPENCODE_DEFAULT_MODEL


def _litellm_model(provider: str, model: str) -> str:
    if provider == "openrouter":
        if model.startswith("openrouter/"):
            return model
        return f"openrouter/{model}"
    if model.startswith("openai/"):
        return model
    return f"openai/{model}"


__all__ = [
    "OPENCODE_ZEN_BASE_URL",
    "OPENROUTER_BASE_URL",
    "RankerLlmTarget",
    "resolve_ranker_llm",
]
