"""Diagnostic tests for basket mean-reversion exit bug.

Found: `BasketStrategy._close_position()` (line 706) creates a CLOSE
signal with ``id=str(uuid4())`` instead of ``id=position.id``.

Consequence: `TradeManager.on_trade_signal()` (line 157-167) looks up
the position by ``signal.id`` and never finds it — the close signal is
silently dropped.

Affects: every strategy-driven close path (MEAN_REVERSION, future
partial-exit triggers). RiskManager force-close (SL/TP/timeout) is
unaffected because it correctly uses ``id=position.id``.

This file tests the bug + the mean-reversion PnL math so you can see
what PnL a correct exit *would* produce.
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from src.basket_discovery.models import BasketDiscoveryConfig, DiscoveredBasket
from src.domain import Position, PositionLeg, Signal, TradeLeg
from src.position_manager import BasePositionManager
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.services.trading_service import TradeManagerConfig, TradingService


def _make_strategy(
    config: BasketStrategyConfig,
    *,
    position_manager: BasePositionManager | None = None,
    publisher: MagicMock | None = None,
    strategy_name: str = "basket_strategy",
) -> BasketStrategyService:
    pm = position_manager or MagicMock(spec=BasePositionManager)
    pub = publisher or MagicMock()
    pub.publish = AsyncMock(return_value="mock-id")
    return BasketStrategyService(
        strategy_name,
        config,
        position_manager=pm,
        consumer=None,  # type: ignore[arg-type]
        publisher=pub,  # type: ignore[arg-type]
        db_pool=None,
        exchange_client=MagicMock(),
        process_pool=MagicMock(),
        scheduler=MagicMock(),
        discovery_config=BasketDiscoveryConfig(basket_size=3),
    )

# ============================================================================
# Helpers
# ============================================================================


def create_discovered_basket(
    assets=("BTCUSDT", "ETHUSDT", "SOLUSDT"),
    cointegrating_vector=(0.6, 0.3, 0.1),
    spread_mean=0.0,
    spread_std=0.5,
    half_life_hours=5.0,
) -> DiscoveredBasket:
    now = datetime.now(timezone.utc)
    return DiscoveredBasket(
        assets=assets,
        cointegrating_vector=cointegrating_vector,
        spread_mean=spread_mean,
        spread_std=spread_std,
        half_life_hours=half_life_hours,
        trace_pvalue=0.02,
        correlation=0.85,
        discovered_at=now,
        expires_at=now + timedelta(hours=48),
        lookback_days=30,
    )


def make_active_position(
    position_id: str,
    legs: list,
    metadata: dict | None = None,
) -> Position:
    """Create a realistic open Position as returned by position_manager."""
    pos_legs = []
    for leg in legs:
        pos_legs.append(
            PositionLeg(
                id=leg.get("id", f"{position_id}:{leg['symbol']}"),
                position_id=position_id,
                symbol=leg["symbol"],
                side=leg["side"],
                entry_price=leg["entry_price"],
                expected_entry_price=leg["entry_price"],
                quantity=leg["quantity"],
                current_price=leg["current_price"],
                unrealized_pnl=leg.get("unrealized_pnl", 0.0),
            )
        )
    return Position(
        id=position_id,
        strategy_type="basket_strategy",
        legs=pos_legs,
        status="OPEN",
        total_realized_pnl=0.0,
        total_unrealized_pnl=sum(leg.get("unrealized_pnl", 0.0) for leg in legs),
        total_expected_pnl=0.0,
        metadata=metadata or {},
    )


# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def config() -> BasketStrategyConfig:
    return BasketStrategyConfig(
        zscore_entry=2.0,
        zscore_exit=0.5,
        basket_capital_usd=1000.0,
        max_positions=1,
        commission_rate=0.0005,
        min_profit_margin_pct=0.001,
        log_interval=5.0,
    )


@pytest.fixture
def basket() -> DiscoveredBasket:
    return create_discovered_basket()


@pytest.fixture
def strategy(config, basket) -> BasketStrategyService:
    mock_pm = MagicMock(spec=BasePositionManager)
    mock_publisher = MagicMock()
    mock_publisher.publish = AsyncMock(return_value="mock-id")

    strat = _make_strategy(
        config,
        position_manager=mock_pm,
        publisher=mock_publisher,
    )
    for asset in basket.assets:
        strat._register_symbol(asset)
    strat.basket_manager.add_basket(
        basket.assets, discovered=basket, expires_at=basket.expires_at
    )
    return strat


# ============================================================================
# Test 1: Verify the fix — signal.id == position.id
# ============================================================================


@pytest.mark.asyncio
async def test_close_signal_id_matches_position(strategy, basket):
    """FIXED: _close_position now uses position.id for signal.id.

    TradeManager looks up the position by signal.id. With the fix, the
    lookup succeeds and the close signal is executed.
    """
    position = make_active_position(
        position_id="pos_mean_revert_001",
        legs=[
            {
                "symbol": "BTCUSDT",
                "side": "LONG",
                "entry_price": 40000.0,
                "quantity": 0.01,
                "current_price": 40000.0,
            },
            {
                "symbol": "ETHUSDT",
                "side": "SHORT",
                "entry_price": 2500.0,
                "quantity": 0.20,
                "current_price": 2500.0,
            },
            {
                "symbol": "SOLUSDT",
                "side": "SHORT",
                "entry_price": 150.0,
                "quantity": 3.0,
                "current_price": 150.0,
            },
        ],
        metadata={"basket_assets": list(basket.assets)},
    )

    await strategy._close_position(position, "MEAN_REVERSION")

    assert strategy.publisher.publish.called
    call_args = strategy.publisher.publish.call_args[0]
    signal_json = call_args[1]["data"]
    signal_dict = json.loads(signal_json)

    # THE FIX: signal.id == position.id
    assert signal_dict["id"] == position.id, (
        f"signal.id={signal_dict['id']} should equal position.id={position.id}. "
        "TradeManager looks up position by signal.id."
    )
    assert signal_dict["signal_type"] == "CLOSE"
    # Legs carry real quantities and prices
    for leg in signal_dict["legs"]:
        assert leg["quantity"] is not None
        assert leg["price"] is not None and leg["price"] > 0
        assert leg["id"] is not None


@pytest.mark.asyncio
async def test_trademanager_executes_close_signal(strategy, basket):
    """Integration: the fixed CLOSE signal reaches TradeManager and executes."""
    position = make_active_position(
        position_id="pos_executed_002",
        legs=[
            {
                "symbol": "BTCUSDT",
                "side": "LONG",
                "entry_price": 40000.0,
                "quantity": 0.01,
                "current_price": 40000.0,
            },
            {
                "symbol": "ETHUSDT",
                "side": "SHORT",
                "entry_price": 2500.0,
                "quantity": 0.20,
                "current_price": 2500.0,
            },
            {
                "symbol": "SOLUSDT",
                "side": "SHORT",
                "entry_price": 150.0,
                "quantity": 3.0,
                "current_price": 150.0,
            },
        ],
        metadata={"basket_assets": list(basket.assets)},
    )

    await strategy._close_position(position, "MEAN_REVERSION")

    call_args = strategy.publisher.publish.call_args[0]
    signal_json = call_args[1]["data"]
    signal = Signal(**json.loads(signal_json))

    # TradeManager finds the position by signal.id (now == position.id)
    mock_execution = AsyncMock()
    mock_execution.execute = AsyncMock(
        return_value=MagicMock(
            success=True,
            orders=[],
            total_latency_ms=0,
            error=None,
        )
    )
    mock_pm = MagicMock(spec=BasePositionManager)
    mock_pm.get_all_active_positions = AsyncMock(return_value=[position])
    mock_pm.close_position = AsyncMock(return_value=position)
    mock_consumer = MagicMock()
    mock_pub = MagicMock()
    mock_pub.publish = AsyncMock()

    tm = TradingService(
        config=TradeManagerConfig(),
        consumer=mock_consumer,
        publisher=mock_pub,
        position_manager=mock_pm,
        execution_engine=mock_execution,
    )

    await tm.on_trade_signal(signal)

    # TradeManager finds the position and executes
    mock_execution.execute.assert_awaited_once()
    mock_pm.close_position.assert_awaited_once_with(
        position.id,
        exit_prices={},
        expected_exit_prices={},
        metadata=None,
    )


# ============================================================================
# Test 2: Show the correct behaviour (what SHOULD happen)
# ============================================================================


@pytest.mark.asyncio
async def test_close_signal_with_correct_id(strategy, basket):
    """Demonstrate what the CLOSE signal SHOULD look like.

    When signal.id == position.id, TradeManager correctly finds the
    position and executes the close.
    """
    position = make_active_position(
        position_id="pos_correct_003",
        legs=[
            {
                "symbol": "BTCUSDT",
                "side": "LONG",
                "entry_price": 40000.0,
                "quantity": 0.01,
                "current_price": 40000.0,
            },
            {
                "symbol": "ETHUSDT",
                "side": "SHORT",
                "entry_price": 2500.0,
                "quantity": 0.20,
                "current_price": 2500.0,
            },
            {
                "symbol": "SOLUSDT",
                "side": "SHORT",
                "entry_price": 150.0,
                "quantity": 3.0,
                "current_price": 150.0,
            },
        ],
        metadata={"basket_assets": list(basket.assets)},
    )

    # Construct the signal CORRECTLY:
    correct_signal = Signal(
        id=position.id,  # ← THE FIX: use position.id
        strategy=strategy.strategy_name,
        signal_type="CLOSE",
        legs=[
            TradeLeg(
                id=leg.id,
                symbol=leg.symbol,
                side="SELL" if leg.side == "LONG" else "BUY",
                quantity=leg.quantity,
                price=leg.current_price or leg.entry_price,
            )
            for leg in position.legs
        ],
        confidence=1.0,
        metadata={"reason": "MEAN_REVERSION"},
    )

    # Route through TradeManager
    mock_execution = AsyncMock()
    mock_execution.execute = AsyncMock(
        return_value=MagicMock(
            success=True,
            orders=[],
            total_latency_ms=0,
            error=None,
        )
    )
    mock_pm = MagicMock(spec=BasePositionManager)
    mock_pm.get_all_active_positions = AsyncMock(return_value=[position])
    mock_pm.close_position = AsyncMock(return_value=position)
    mock_consumer = MagicMock()
    mock_pub = MagicMock()
    mock_pub.publish = AsyncMock()

    tm = TradingService(
        config=TradeManagerConfig(),
        consumer=mock_consumer,
        publisher=mock_pub,
        position_manager=mock_pm,
        execution_engine=mock_execution,
    )

    await tm.on_trade_signal(correct_signal)

    # TradeManager finds the position and executes
    mock_execution.execute.assert_awaited_once()
    mock_pm.close_position.assert_awaited_once_with(
        position.id,
        exit_prices={},
        expected_exit_prices={},
        metadata=None,
    )


# ============================================================================
# Test 3: Mean reversion PnL math
# ============================================================================


def test_mean_reversion_profit_math():
    """Calculate what PnL a mean-reversion close would produce.

    Uses a realistic basket position at entry (z=2.5) and exit (z=0.4)
    to show the expected profit.
    """
    basket_capital = 1000.0
    zscore_exit = 0.5
    commission_rate = 0.0005
    min_profit_margin_pct = 0.001

    # Basket: 3 assets with cointegrating vector w
    w = np.array([0.6, 0.3, 0.1])
    total_abs_w = float(np.sum(np.abs(w)))  # 1.0

    # Discovery stats
    spread_mean = 0.0
    spread_std = 0.5

    # --- Entry: z = 2.5 (beyond entry threshold of 2.0) ---
    z_entry = 2.5
    spread_entry = spread_mean + z_entry * spread_std  # = 1.25
    # direction = -1 (short the spread, since z > 0)

    # --- After mean reversion: z drops to 0.4 (below exit threshold of 0.5) ---
    z_exit = 0.4
    spread_exit = spread_mean + z_exit * spread_std  # = 0.20

    # --- PnL calculation ---
    # short spread = profit when spread falls
    spread_change = spread_entry - spread_exit  # 1.25 - 0.20 = 1.05
    # PnL as % of notional = spread_change / total_abs_w
    pnl_pct = spread_change / total_abs_w  # 1.05 / 1.0 = 1.05 = 105%
    pnl_usd = pnl_pct * basket_capital  # $1050

    # --- Commission ---
    total_commission_pct = 2 * commission_rate  # 0.001 = 0.1%
    commission_usd = total_commission_pct * basket_capital  # $1.0

    # --- Net PnL ---
    net_pnl_usd = pnl_usd - commission_usd  # $1049

    # --- Profitability gate (entry side) ---
    z_change = abs(z_entry) - zscore_exit  # 2.5 - 0.5 = 2.0
    expected_spread_change = z_change * spread_std  # 2.0 * 0.5 = 1.0
    expected_profit_pct = expected_spread_change / total_abs_w  # 1.0 / 1.0 = 1.0 = 100%
    total_commission_pct = 2 * commission_rate  # 0.001
    min_required = total_commission_pct + min_profit_margin_pct  # 0.002 = 0.2%

    assert expected_profit_pct > min_required, "Entry: position is NOT profitable"
    assert net_pnl_usd > 0, "Mean reversion would yield positive PnL"

    # Print results for visibility
    print("\n" + "=" * 60)
    print("MEAN REVERSION PnL SIMULATION")
    print("=" * 60)
    print(f"Basket capital:       ${basket_capital:.2f}")
    print(f"Spread std:           {spread_std} (from discovery)")
    print(f"Total |w|:            {total_abs_w}")
    print(f"\nEntry z-score:        {z_entry}")
    print(f"Exit z-score:         {z_exit} (below zscore_exit={zscore_exit})")
    print(f"Spread entry:         {spread_entry:.4f}")
    print(f"Spread exit:          {spread_exit:.4f}")
    print(f"Spread change:        {spread_change:.4f}")
    print(f"\nGross PnL %:          {pnl_pct * 100:.2f}%")
    print(f"Gross PnL USD:        ${pnl_usd:.2f}")
    print(f"Commission (2× sides): ${commission_usd:.2f}")
    print(f"Net PnL USD:          ${net_pnl_usd:.2f}")
    print("\nEntry profit check:")
    print(f"  Expected profit %:  {expected_profit_pct * 100:.4f}%")
    print(f"  Min required %:     {min_required * 100:.4f}%")
    print(f"  Profitable:         {expected_profit_pct > min_required}")
    print("=" * 60)


def test_mean_reversion_profit_realistic():
    """Simulate a more realistic scenario with smaller spread std.

    If the spread_std is small (e.g. 0.05 instead of 0.5), the PnL
    will be much smaller. This helps understand the user's observation
    that manual close yielded only $15.
    """
    basket_capital = 1000.0
    zscore_exit = 0.5
    commission_rate = 0.0005

    w = np.array([0.6, 0.3, 0.1])
    total_abs_w = float(np.sum(np.abs(w)))

    # Small spread_std (tight cointegration)
    spread_std = 0.05
    spread_mean = 0.0

    # Entry at z=2.5, exit at z=0.4
    z_entry = 2.5
    z_exit = 0.4
    spread_entry = spread_mean + z_entry * spread_std
    spread_exit = spread_mean + z_exit * spread_std
    spread_change = spread_entry - spread_exit

    pnl_pct = spread_change / total_abs_w
    pnl_usd = pnl_pct * basket_capital
    commission_usd = (2 * commission_rate) * basket_capital
    net_pnl_usd = pnl_usd - commission_usd

    print("\n" + "=" * 60)
    print("REALISTIC SCENARIO (small spread_std)")
    print("=" * 60)
    print(f"Spread std:           {spread_std}")
    print(f"Spread change:        {spread_change:.4f}")
    print(f"Gross PnL USD:        ${pnl_usd:.2f}")
    print(f"Commission:           ${commission_usd:.2f}")
    print(f"Net PnL USD:          ${net_pnl_usd:.2f}")
    print("=" * 60)

    # If $15 was the actual PnL, what spread_std would produce that?
    target_pnl = 15.0
    target_spread_change = (target_pnl + commission_usd) / basket_capital * total_abs_w
    target_spread_std = target_spread_change / (abs(z_entry) - zscore_exit)
    print(f"\nTo get ${target_pnl} net PnL with z_entry={z_entry}:")
    print(f"  Required spread_std ≈ {target_spread_std:.4f}")
    print("=" * 60)


# ============================================================================
# Test 4: Existing tests pass with the fix
# ============================================================================


@pytest.mark.asyncio
async def test_process_basket_mean_reversion_publishes_signal(strategy, basket):
    """The existing test_exit_closes_position_on_mean_reversion now passes
    correctly — the fix means signal.id == position.id."""

    def _mock_leg(symbol, side):
        leg = MagicMock(symbol=symbol, side=side)
        leg.id = f"leg_{symbol}"
        leg.quantity = 0.01
        leg.current_price = 40000.0 if symbol == "BTCUSDT" else 2500.0
        leg.entry_price = leg.current_price
        return leg

    position = MagicMock(spec=Position)
    position.id = "test_pos_1"
    position.legs = [
        _mock_leg("BTCUSDT", "LONG"),
        _mock_leg("ETHUSDT", "SHORT"),
        _mock_leg("SOLUSDT", "SHORT"),
    ]
    position.metadata = {"basket_assets": list(basket.assets)}

    strategy.position_manager.get_active_positions.return_value = [position]

    w = np.array(basket.cointegrating_vector)
    log_prices = np.log([40000.0, 2500.0, 150.0])
    state = strategy._baskets[basket.assets]
    state.metadata.spread_mean = float(w @ log_prices)
    state.metadata.spread_std = 0.01

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("SOLUSDT", 150.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket)

    assert strategy.publisher.publish.called
    call_args = strategy.publisher.publish.call_args[0]
    signal_dict = json.loads(call_args[1]["data"])
    assert signal_dict["signal_type"] == "CLOSE"
    # With the fix, signal.id == position.id
    assert signal_dict["id"] == position.id
    # Legs carry correct data
    for leg in signal_dict["legs"]:
        assert leg["quantity"] is not None
        assert leg["price"] is not None and leg["price"] > 0
