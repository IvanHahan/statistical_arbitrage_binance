"""Unit tests for TradeManager ratio-weighted sizing (ADR-016 D4).

The sizing contract: ``TradeManager.execute`` sizes legs by
``|ratio_i| / Σ|ratio_j| × notional`` (not equal-dollar split).

This is a cross-component contract primarily affecting the basket
strategy (cointegrating-vector weights). The basket's leg ``ratio``
is the cointegrating-vector component; under the new contract the
basket becomes correctly dollar-neutral.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.domain import Signal, TradeLeg
from src.execution.base import BaseExecutionEngine
from src.position_manager import BasePositionManager
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.services.trading_service import TradeManagerConfig, TradingService


def _make_trade_manager(
    position_budget_usd: float = 1000.0,
) -> TradingService:
    """Create a TradingService with mocked deps for sizing tests."""
    config = TradeManagerConfig(position_budget_usd=position_budget_usd)
    consumer = MagicMock(spec=BaseConsumer)
    publisher = AsyncMock(spec=BasePublisher)
    pm = AsyncMock(spec=BasePositionManager)
    engine = AsyncMock(spec=BaseExecutionEngine)
    engine.execute = AsyncMock(return_value=MagicMock(success=True))
    return TradingService(
        config=config,
        consumer=consumer,
        publisher=publisher,
        position_manager=pm,
        execution_engine=engine,
    )


def _make_signal(
    legs: list[tuple[str, str, float, float | None]],
    position_budget_usd: float | None = None,
) -> Signal:
    """Build a Signal with legs (symbol, side, ratio, price)."""
    trade_legs = []
    for symbol, side, ratio, price in legs:
        trade_legs.append(TradeLeg(symbol=symbol, side=side, ratio=ratio, price=price))
    metadata = {}
    if position_budget_usd is not None:
        metadata["position_budget_usd"] = position_budget_usd
    return Signal(
        strategy="test",
        signal_type="OPEN",
        legs=trade_legs,
        confidence=1.0,
        metadata=metadata,
    )


# ============================================================================
# Tests: Ratio-Weighted Sizing (ADR-016 D4)
# ============================================================================


@pytest.mark.asyncio
async def test_basket_3leg_ratio_weighted_sizing():
    """3-leg basket: leg notional ∝ |ratio_i|, not equal split.

    w = [0.6, 0.3, 0.1] → 60/30/10 split, not 33/33/33.
    """
    tm = _make_trade_manager(position_budget_usd=1000.0)
    signal = _make_signal(
        [
            ("BTCUSDT", "BUY", 0.6, 40000.0),
            ("ETHUSDT", "SELL", 0.3, 2500.0),
            ("BNBUSDT", "SELL", 0.1, 300.0),
        ],
        position_budget_usd=1000.0,
    )

    await tm.execute(signal)

    # Verify leg quantities are sized by ratio
    legs = signal.legs
    # leg_budget_i = (|ratio_i| / Σ|ratio_j|) × notional
    # Σ|ratio| = 0.6 + 0.3 + 0.1 = 1.0
    # BTC: 0.6/1.0 × 1000 = 600 → qty = 600 / 40000 = 0.015
    # ETH: 0.3/1.0 × 1000 = 300 → qty = 300 / 2500 = 0.12
    # BNB: 0.1/1.0 × 1000 = 100 → qty = 100 / 300 = 0.333...
    assert legs[0].quantity == pytest.approx(600.0 / 40000.0, rel=1e-6)
    assert legs[1].quantity == pytest.approx(300.0 / 2500.0, rel=1e-6)
    assert legs[2].quantity == pytest.approx(100.0 / 300.0, rel=1e-6)


@pytest.mark.asyncio
async def test_pair_2leg_hedge_ratio_sizing():
    """2-leg basket: budget fractions derived from w so q2/q1 = w.

    The basket converts the cointegrating-vector component w=15 into
    budget fractions: r1 = p1/(p1+w·p2), r2 = w·p2/(p1+w·p2).
    With p1=40000, p2=2500, w=15:
      r1 = 40000/(40000+37500) = 40000/77500 ≈ 0.5161
      r2 = 37500/77500          ≈ 0.4839
    leg1: 0.5161 × 1000 = 516.1 → qty = 516.1 / 40000 ≈ 0.0129
    leg2: 0.4839 × 1000 = 483.9 → qty = 483.9 / 2500 ≈ 0.1936
    Check: q2/q1 = 0.1936 / 0.0129 = 15.0 = w ✓
    """
    tm = _make_trade_manager(position_budget_usd=1000.0)
    p1, p2, beta = 40000.0, 2500.0, 15.0
    denom = p1 + beta * p2
    r1 = p1 / denom
    r2 = beta * p2 / denom
    signal = _make_signal(
        [
            ("BTCUSDT", "BUY", r1, p1),
            ("ETHUSDT", "SELL", r2, p2),
        ],
    )
    # No position_budget_usd in metadata → falls back to config default
    await tm.execute(signal)

    legs = signal.legs
    q1 = legs[0].quantity
    q2 = legs[1].quantity
    assert q1 == pytest.approx(r1 * 1000.0 / p1, rel=1e-6)
    assert q2 == pytest.approx(r2 * 1000.0 / p2, rel=1e-6)
    # The defining property: quantities are in the hedge ratio β.
    assert q2 / q1 == pytest.approx(beta, rel=1e-6)


@pytest.mark.asyncio
async def test_signal_metadata_notional_overrides_config():
    """signal.metadata['position_budget_usd'] overrides config default."""
    tm = _make_trade_manager(position_budget_usd=1000.0)
    signal = _make_signal(
        [
            ("BTCUSDT", "BUY", 0.5, 40000.0),
            ("ETHUSDT", "SELL", 0.5, 2500.0),
        ],
        position_budget_usd=500.0,  # override
    )
    await tm.execute(signal)

    # 0.5/1.0 × 500 = 250 each
    assert signal.legs[0].quantity == pytest.approx(250.0 / 40000.0, rel=1e-6)
    assert signal.legs[1].quantity == pytest.approx(250.0 / 2500.0, rel=1e-6)


@pytest.mark.asyncio
async def test_equal_split_when_all_ratios_are_1():
    """When all ratios are 1.0 (default), sizing is equal split.

    Σ|ratio| = len(legs) → each leg gets 1/len(legs) × notional.
    This preserves backward compat for strategies that don't set ratio.
    """
    tm = _make_trade_manager(position_budget_usd=900.0)
    signal = _make_signal(
        [
            ("A", "BUY", 1.0, 100.0),
            ("B", "SELL", 1.0, 100.0),
            ("C", "BUY", 1.0, 100.0),
        ],
    )
    await tm.execute(signal)

    # 1/3 × 900 = 300 each → qty = 300/100 = 3.0
    for leg in signal.legs:
        assert leg.quantity == pytest.approx(3.0, rel=1e-6)


@pytest.mark.asyncio
async def test_leg_without_price_uses_quote_qty():
    """Leg with no price gets quote_qty = leg_budget (not quantity)."""
    tm = _make_trade_manager(position_budget_usd=1000.0)
    signal = _make_signal(
        [
            ("A", "BUY", 0.5, None),
            ("B", "SELL", 0.5, None),
        ],
    )
    await tm.execute(signal)

    # 0.5/1.0 × 1000 = 500 each
    assert signal.legs[0].quote_qty == pytest.approx(500.0, rel=1e-6)
    assert signal.legs[1].quote_qty == pytest.approx(500.0, rel=1e-6)
