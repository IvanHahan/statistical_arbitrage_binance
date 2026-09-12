"""Sampling policy shared by basket discovery and agent screener funnels."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class SamplePolicy(BaseModel):
    """How to draw ``sample_size`` ids from a scored pool."""

    sample_size: int = Field(ge=1)
    method: Literal["top_n", "weighted", "stratified", "epsilon", "rotate"] = "top_n"
    seed: Literal["daily", "hourly", "random"] = "daily"
    epsilon: float = Field(default=0.2, ge=0.0, le=1.0)
    weight_alpha: float = Field(default=0.5, ge=0.0, le=1.0)
    core_ids: list[str] = Field(default_factory=list)
    rotate_order: Literal["ranked", "symbol"] = Field(
        default="symbol",
        description="rotate: ranked=sliding window on weight order; symbol=sort by id.",
    )


__all__ = ["SamplePolicy"]
