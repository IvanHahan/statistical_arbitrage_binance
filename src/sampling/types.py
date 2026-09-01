"""Shared types for scored-pool sampling."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScoredItem:
    """One item in a pool with sort/sampling weight and optional stratum."""

    id: str
    weight: float = 1.0
    stratum: str = "default"


__all__ = ["ScoredItem"]
