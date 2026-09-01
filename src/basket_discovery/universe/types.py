"""Shared types for the basket discovery universe funnel (ADR-022)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LiquidSymbol:
    """One symbol in the liquid pool with optional weight and stratum."""

    symbol: str
    weight: float = 1.0
    stratum: str = "default"


__all__ = ["LiquidSymbol"]
