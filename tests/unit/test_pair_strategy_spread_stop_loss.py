"""Unit tests for PairsStrategy per-position risk thresholds (ADR-018 D3).

Tests that PairsStrategy stamps stop_loss_pct and max_holding_period
on Signal metadata when opening a position.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import numpy as np
import pytest

from src.domain import Position, PositionLeg, TradeLeg
from src.strategies.pair_strategy import (
    PairsStrategy,
    PairsStrategyConfig,
    SpreadAnalysis,
)
from src.position_manager import BasePositionManager


@pytest.fixture
def config() -> PairsStrategyConfig:
    return PairsStrategyConfig(
        zscore_entry=2.0,
        zscore_exit=0.5,
        min_correlation=0.7,
        stop_loss_spread_multiplier=3.0,
        half_life_multiplier=5.0,
    )


@pytest.fixture
def strategy(config: PairsStrategyConfig) -> PairsStrategy:
    mock_pm = MagicMock(spec=BasePositionManager)
    mock_publisher = MagicMock()
    mock_publisher.publish = AsyncMock(return_value="mock-id")
    strat = PairsStrategy(
        config=config,
        position_manager=mock_pm,
        publisher=mock_publisher,
    )
    return strat


@pytest.fixture
def analysis() -> SpreadAnalysis:
    prices1 = np.array([100.0, 101.0, 102.0, 99.0, 98.0])
    prices2 = np.array([50.0, 50.5, 51.0, 49.5, 49.0])
    spread = prices1 - 2.0 * prices2
    return SpreadAnalysis(
        ratio=2.0,
        spread_series=spread,
        current_spread=float(spread[-1]),
        mean_spread=float(np.mean(spread)),
        std_spread=2.0,
        z_score=-2.5,
        correlation=0.85,
    )


# -----------------------------------------------------------------------
# stop_loss_pct computation
# -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_loss_pct_computed(
    strategy: PairsStrategy, analysis: SpreadAnalysis
) -> None:
    """stop_loss_pct is computed from std_spread, avg_entry_price, and multiplier."""
    pair = ("BTCUSDT", "ETHUSDT")

    # Inject a pair into the pair manager so it's tracked
    strategy.pair_manager.add_pair(pair, discovered=None, expires_at=datetime.now(timezone.utc) + timedelta(hours=48))
    strategy.pair_manager.record_entry(pair)  # Reset backoff so _manage_entries doesn't skip

    price1 = 100.0
    price2 = 50.0
    avg_entry = (price1 + abs(analysis.ratio) * price2) / 2  # (100 + 2*50)/2 = 100

    with patch.object(strategy, "_should_open_position", return_value="SHORT_PAIR"):
        with patch.object(strategy, "open_position", AsyncMock()) as mock_open:
            await strategy._manage_entries(
                analysis=analysis,
                price1=price1,
                price2=price2,
                n_active_positions=0,
                pair=pair,
            )

    mock_open.assert_awaited_once()
    metadata = mock_open.await_args.kwargs["metadata"]
    expected_sl = 3.0 * analysis.std_spread / avg_entry  # 3*2/100 = 0.06
    assert metadata["stop_loss_pct"] == pytest.approx(expected_sl)


@pytest.mark.asyncio
async def test_stop_loss_pct_zero_avg_price(
    strategy: PairsStrategy, analysis: SpreadAnalysis
) -> None:
    """When avg_entry_price is 0, stop_loss_pct is None (safe fallback)."""
    analysis_high_ratio = SpreadAnalysis(
        ratio=100.0,
        spread_series=analysis.spread_series,
        current_spread=analysis.current_spread,
        mean_spread=analysis.mean_spread,
        std_spread=2.0,
        z_score=-2.5,
        correlation=0.85,
    )
    pair = ("BTCUSDT", "ZERO")
    strategy.pair_manager.add_pair(pair, discovered=None, expires_at=datetime.now(timezone.utc) + timedelta(hours=48))
    strategy.pair_manager.record_entry(pair)

    with patch.object(strategy, "_should_open_position", return_value="SHORT_PAIR"):
        with patch.object(strategy, "open_position", AsyncMock()) as mock_open:
            await strategy._manage_entries(
                analysis=analysis_high_ratio,
                price1=0.0,  # zero price
                price2=0.0,  # zero price
                n_active_positions=0,
                pair=pair,
            )

    mock_open.assert_awaited_once()
    metadata = mock_open.await_args.kwargs["metadata"]
    assert metadata["stop_loss_pct"] is None


# -----------------------------------------------------------------------
# max_holding_period from half-life
# -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_max_holding_period_from_half_life(
    strategy: PairsStrategy, analysis: SpreadAnalysis
) -> None:
    """max_holding_period is computed from discovery half-life."""
    pair = ("BTCUSDT", "ETHUSDT")

    # Simulate a discovered pair with half_life_hours metadata
    from src.pair_discovery.models import DiscoveredPair

    mock_discovered = MagicMock(spec=DiscoveredPair)
    mock_discovered.half_life_hours = 4.0
    strategy.pair_manager.add_pair(
        pair,
        discovered=mock_discovered,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=48),
    )
    strategy.pair_manager.record_entry(pair)

    with patch.object(strategy, "_should_open_position", return_value="SHORT_PAIR"):
        with patch.object(strategy, "open_position", AsyncMock()) as mock_open:
            await strategy._manage_entries(
                analysis=analysis,
                price1=100.0,
                price2=50.0,
                n_active_positions=0,
                pair=pair,
            )

    mock_open.assert_awaited_once()
    metadata = mock_open.await_args.kwargs["metadata"]
    expected_hp = int(4.0 * strategy.config.half_life_multiplier * 3600)  # 4*5*3600 = 72000
    assert metadata["max_holding_period"] == expected_hp


@pytest.mark.asyncio
async def test_max_holding_period_fallback_no_discovery(
    strategy: PairsStrategy, analysis: SpreadAnalysis
) -> None:
    """When pair has no discovered metadata, max_holding_period is None (fallback to global)."""
    pair = ("BTCUSDT", "ETHUSDT")
    strategy.pair_manager.add_pair(
        pair,
        discovered=None,  # No discovered metadata
        expires_at=datetime.now(timezone.utc) + timedelta(hours=48),
    )
    strategy.pair_manager.record_entry(pair)

    with patch.object(strategy, "_should_open_position", return_value="SHORT_PAIR"):
        with patch.object(strategy, "open_position", AsyncMock()) as mock_open:
            await strategy._manage_entries(
                analysis=analysis,
                price1=100.0,
                price2=50.0,
                n_active_positions=0,
                pair=pair,
            )

    mock_open.assert_awaited_once()
    metadata = mock_open.await_args.kwargs["metadata"]
    assert metadata["max_holding_period"] is None


# -----------------------------------------------------------------------
# Config defaults preserve existing behaviour
# -----------------------------------------------------------------------


def test_config_defaults() -> None:
    """Default config values mean old configs without the new fields work."""
    cfg = PairsStrategyConfig()
    assert cfg.stop_loss_spread_multiplier == 3.0
    assert cfg.half_life_multiplier == 5.0
