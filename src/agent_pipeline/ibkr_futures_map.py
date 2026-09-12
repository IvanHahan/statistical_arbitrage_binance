"""IBKR futures root → Yahoo LLM ticker helpers (ADR-023)."""

from __future__ import annotations

from typing import Mapping, Optional

from src.agent_pipeline.schemas import AgentCandidate
from src.infra.exchange.ibkr_contracts import normalize_symbol

# Notional = mid_price × multiplier (USD per index/point move).
FUTURES_MULTIPLIERS: dict[str, float] = {
    "ES": 50.0,
    "NQ": 20.0,
    "RTY": 50.0,
    "YM": 5.0,
    "CL": 1000.0,
    "GC": 100.0,
    "NG": 10000.0,
    "ZB": 1000.0,
    "ZN": 1000.0,
    "SI": 5000.0,
    "HG": 25000.0,
}


def futures_root_to_llm_ticker(
    root: str,
    symbol_map: Mapping[str, str] | None = None,
) -> str:
    """Return Yahoo ticker for TradingAgents; default ``{ROOT}=F``."""
    norm = normalize_symbol(root)
    if symbol_map:
        direct = symbol_map.get(norm) or symbol_map.get(root)
        if direct:
            return direct.strip()
        for key, val in symbol_map.items():
            if normalize_symbol(key) == norm:
                return val.strip()
    return f"{norm}=F"


def futures_notional_per_contract(root: str, mid_price: float) -> float:
    """USD notional for one futures contract at *mid_price*."""
    mult = FUTURES_MULTIPLIERS.get(normalize_symbol(root), 1.0)
    return max(mid_price, 0.0) * mult


def resolve_execution_symbol(candidate: AgentCandidate) -> Optional[str]:
    """IBKR root from candidate; None if missing."""
    raw = candidate.execution_symbol
    if not raw or not str(raw).strip():
        return None
    return normalize_symbol(str(raw))


__all__ = [
    "FUTURES_MULTIPLIERS",
    "futures_notional_per_contract",
    "futures_root_to_llm_ticker",
    "resolve_execution_symbol",
]
