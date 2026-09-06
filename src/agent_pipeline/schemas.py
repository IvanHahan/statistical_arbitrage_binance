"""Pydantic payloads for agent pipeline events (ADR-020)."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

AGENT_SCHEMA_VERSION = 1


class AgentCandidate(BaseModel):
    """One screened ticker awaiting TradingAgents analysis."""

    yahoo_ticker: str
    binance_symbol: Optional[str] = None
    execution_symbol: Optional[str] = None
    score: float = 0.0
    reason: str = ""
    extras: dict[str, Any] = Field(default_factory=dict)


class AgentDecisionPayload(BaseModel):
    """In-process agent analysis result applied by :class:`AgentStrategy`."""

    schema_version: int = AGENT_SCHEMA_VERSION
    strategy_name: str
    yahoo_ticker: str
    binance_symbol: Optional[str] = None
    execution_symbol: Optional[str] = None
    analysis_date: str
    rating: str = "Hold"
    action: Literal["Buy", "Hold", "Sell"] = "Hold"
    confidence: Optional[float] = None
    summary: str = ""
    raw_ref: Optional[str] = None
    extras: dict[str, Any] = Field(default_factory=dict)
