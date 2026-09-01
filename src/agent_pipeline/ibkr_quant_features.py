"""Quant anomaly feature helpers for IBKR futures agent screener (ADR-024)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence

import numpy as np

from src.domain import Candlestick


@dataclass(frozen=True)
class QuantFeatureVector:
    """Raw and percentile-ranked features for one futures root."""

    symbol: str
    volume_z: float = 0.0
    gap_pct: float = 0.0
    atr_ratio: float = 0.0
    momentum: float = 0.0
    rsi_extreme: float = 0.0
    breakout: float = 0.0
    news_spike: float = 0.0
    composite: float = 0.0


def _percentile_ranks(
    values: Sequence[float], *, higher_is_better: bool
) -> List[float]:
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [1.0]
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg_rank = (i + j + 2) / 2.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1
    out: List[float] = []
    for r in ranks:
        pct = (r - 1.0) / (n - 1) if n > 1 else 1.0
        out.append(pct if higher_is_better else 1.0 - pct)
    return out


def _compute_rsi(closes: np.ndarray, period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    deltas = np.diff(closes[-(period + 1) :])
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = float(np.mean(gains))
    avg_loss = float(np.mean(losses))
    if avg_loss <= 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _compute_atr(candles: Sequence[Candlestick], period: int = 14) -> float:
    if len(candles) < 2:
        return 0.0
    trs: List[float] = []
    prev_close = candles[0].close
    for c in candles[1:]:
        tr = max(
            c.high - c.low,
            abs(c.high - prev_close),
            abs(c.low - prev_close),
        )
        trs.append(tr)
        prev_close = c.close
    if not trs:
        return 0.0
    window = trs[-period:] if len(trs) >= period else trs
    return float(np.mean(window))


def compute_raw_features(
    symbol: str,
    candles: Sequence[Candlestick],
) -> Dict[str, float]:
    """Compute cheap anomaly features from daily OHLCV bars."""
    if len(candles) < 5:
        return {
            "volume_z": 0.0,
            "gap_pct": 0.0,
            "atr_ratio": 0.0,
            "momentum": 0.0,
            "rsi_extreme": 0.0,
            "breakout": 0.0,
        }

    volumes = np.array([c.volume for c in candles], dtype=float)
    closes = np.array([c.close for c in candles], dtype=float)
    highs = np.array([c.high for c in candles], dtype=float)
    lows = np.array([c.low for c in candles], dtype=float)

    vol_tail = volumes[-21:-1] if len(volumes) > 21 else volumes[:-1]
    vol_mean = float(np.mean(vol_tail)) if len(vol_tail) else 0.0
    vol_std = float(np.std(vol_tail)) if len(vol_tail) > 1 else 0.0
    latest_vol = float(volumes[-1])
    volume_z = (
        (latest_vol - vol_mean) / vol_std if vol_std > 1e-9 else 0.0
    )

    prev_close = float(closes[-2]) if len(closes) >= 2 else float(closes[-1])
    gap_pct = abs(float(candles[-1].open) - prev_close) / max(abs(prev_close), 1e-9)

    atr_now = _compute_atr(candles[-(15):], period=14)
    atr_hist = _compute_atr(candles[:-1], period=14)
    atr_ratio = atr_now / max(atr_hist, 1e-9) if atr_hist > 0 else 1.0

    lookback = min(20, len(closes) - 1)
    momentum = 0.0
    if lookback > 0 and closes[-lookback - 1] > 0:
        momentum = abs(closes[-1] / closes[-lookback - 1] - 1.0)

    rsi = _compute_rsi(closes)
    rsi_extreme = abs(rsi - 50.0) / 50.0

    if len(highs) > 21:
        window_high = float(np.max(highs[-21:-1]))
        window_low = float(np.min(lows[-21:-1]))
    else:
        window_high = float(np.max(highs[:-1]))
        window_low = float(np.min(lows[:-1]))
    last_close = float(closes[-1])
    breakout = 0.0
    if window_high > window_low:
        if last_close >= window_high:
            breakout = (last_close - window_high) / max(window_high, 1e-9)
        elif last_close <= window_low:
            breakout = (window_low - last_close) / max(window_low, 1e-9)

    return {
        "volume_z": volume_z,
        "gap_pct": gap_pct,
        "atr_ratio": atr_ratio,
        "momentum": momentum,
        "rsi_extreme": rsi_extreme,
        "breakout": breakout,
    }


def build_composite_scores(
    raw_by_symbol: Dict[str, Dict[str, float]],
    *,
    weights: Dict[str, float],
    news_scores: Dict[str, float] | None = None,
) -> List[QuantFeatureVector]:
    """Percentile-rank features across the pool and compute composite scores."""
    if not raw_by_symbol:
        return []

    symbols = sorted(raw_by_symbol.keys())
    news = news_scores or {}

    vol_z = [raw_by_symbol[s].get("volume_z", 0.0) for s in symbols]
    gap = [raw_by_symbol[s].get("gap_pct", 0.0) for s in symbols]
    atr = [raw_by_symbol[s].get("atr_ratio", 0.0) for s in symbols]
    mom = [raw_by_symbol[s].get("momentum", 0.0) for s in symbols]
    rsi = [raw_by_symbol[s].get("rsi_extreme", 0.0) for s in symbols]
    brk = [raw_by_symbol[s].get("breakout", 0.0) for s in symbols]
    nws = [news.get(s, 0.0) for s in symbols]

    vol_pct = _percentile_ranks([abs(v) for v in vol_z], higher_is_better=True)
    gap_pct = _percentile_ranks(gap, higher_is_better=True)
    atr_pct = _percentile_ranks(atr, higher_is_better=True)
    mom_pct = _percentile_ranks(mom, higher_is_better=True)
    rsi_pct = _percentile_ranks(rsi, higher_is_better=True)
    brk_pct = _percentile_ranks(brk, higher_is_better=True)
    nws_pct = _percentile_ranks(nws, higher_is_better=True)

    w_vol = float(weights.get("volume_z", 0.3))
    w_gap = float(weights.get("gap_atr", 0.25))
    w_mom = float(weights.get("momentum", 0.35))
    w_news = float(weights.get("news", 0.1))
    gap_atr_blend = [(gap_pct[i] + atr_pct[i]) / 2.0 for i in range(len(symbols))]
    momentum_blend = [
        (mom_pct[i] + rsi_pct[i] + brk_pct[i]) / 3.0 for i in range(len(symbols))
    ]

    total_w = w_vol + w_gap + w_mom + w_news
    if total_w <= 0:
        total_w = 1.0

    out: List[QuantFeatureVector] = []
    for i, sym in enumerate(symbols):
        composite = (
            w_vol * vol_pct[i]
            + w_gap * gap_atr_blend[i]
            + w_mom * momentum_blend[i]
            + w_news * nws_pct[i]
        ) / total_w
        raw = raw_by_symbol[sym]
        out.append(
            QuantFeatureVector(
                symbol=sym,
                volume_z=raw.get("volume_z", 0.0),
                gap_pct=raw.get("gap_pct", 0.0),
                atr_ratio=raw.get("atr_ratio", 0.0),
                momentum=raw.get("momentum", 0.0),
                rsi_extreme=raw.get("rsi_extreme", 0.0),
                breakout=raw.get("breakout", 0.0),
                news_spike=news.get(sym, 0.0),
                composite=composite,
            )
        )
    out.sort(key=lambda v: v.composite, reverse=True)
    return out


__all__ = [
    "QuantFeatureVector",
    "build_composite_scores",
    "compute_raw_features",
]
