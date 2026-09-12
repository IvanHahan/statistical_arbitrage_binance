"""Unit tests for IBKR futures LLM ticker mapping (ADR-023)."""

from __future__ import annotations

from src.agent_pipeline.ibkr_futures_map import (
    futures_notional_per_contract,
    futures_root_to_llm_ticker,
    resolve_execution_symbol,
)
from src.agent_pipeline.schemas import AgentCandidate


def test_default_llm_ticker_is_yahoo_futures_suffix():
    assert futures_root_to_llm_ticker("es") == "ES=F"
    assert futures_root_to_llm_ticker("NQ") == "NQ=F"


def test_symbol_map_override():
    assert futures_root_to_llm_ticker("ES", {"ES": "SPY"}) == "SPY"


def test_notional_per_contract_uses_multiplier():
    # ES @ 5000 points × $50/point = $250k per contract
    assert futures_notional_per_contract("ES", 5000.0) == 250_000.0


def test_resolve_execution_symbol_from_candidate():
    cand = AgentCandidate(yahoo_ticker="ES=F", execution_symbol="ES")
    assert resolve_execution_symbol(cand) == "ES"


def test_resolve_execution_symbol_missing():
    cand = AgentCandidate(yahoo_ticker="ES=F")
    assert resolve_execution_symbol(cand) is None
