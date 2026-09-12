"""Unit tests for IBKR quant anomaly features (ADR-024)."""

from __future__ import annotations

from src.agent_pipeline.ibkr_quant_features import (
    build_composite_scores,
    compute_raw_features,
)
from src.domain import Candlestick


def _candle(i: int, close: float, volume: float = 1000.0) -> Candlestick:
    return Candlestick(
        open_time=float(i),
        close_time=float(i),
        open=close - 0.5,
        high=close + 1.0,
        low=close - 1.0,
        close=close,
        volume=volume,
        slow_ema=0.0,
        fast_ema=0.0,
    )


def test_compute_raw_features_returns_expected_keys():
    candles = [_candle(i, 100.0 + i, volume=1000.0 + i * 10) for i in range(30)]
    feats = compute_raw_features("ES", candles)
    assert "volume_z" in feats
    assert "gap_pct" in feats
    assert "momentum" in feats


def test_build_composite_scores_ranks_higher_anomaly_first():
    raw = {
        "ES": {
            "volume_z": 0.1,
            "gap_pct": 0.01,
            "atr_ratio": 1.0,
            "momentum": 0.01,
            "rsi_extreme": 0.1,
            "breakout": 0.0,
        },
        "CL": {
            "volume_z": 3.0,
            "gap_pct": 0.05,
            "atr_ratio": 2.0,
            "momentum": 0.08,
            "rsi_extreme": 0.8,
            "breakout": 0.02,
        },
    }
    ranked = build_composite_scores(
        raw,
        weights={"volume_z": 0.3, "gap_atr": 0.25, "momentum": 0.35, "news": 0.1},
    )
    assert ranked[0].symbol == "CL"
    assert ranked[0].composite >= ranked[1].composite
