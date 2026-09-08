"""Unit tests for BasketStrategy (ADR-016).

Tests cover:
- Configuration validation
- Hot-path end-to-end (on_tick → process_basket with a real price feed)
  — the binding acceptance criterion that prevents the old
  "tests pass, prod crashes" class (the AttributeError bug)
- Z-score computation (price-level spread, not returns)
- Entry criteria (z-score threshold, profitability, capacity)
- Exit criteria (mean reversion — one spread, one z)
- Hedge-ratio leg sizing (cointegrating vector weights)
- Commission formula (2 × rate × Σ|w_i|)
- Signal generation (OPEN/CLOSE)
- on_tick does NOT swallow exceptions silently
- Basket lifecycle (discovery, invalidation, position-closed cleanup)
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
import pytest_asyncio

from src.basket_discovery.models import DiscoveredBasket
from src.data_operations.positions import PositionCRUD
from src.domain import Position, PositionCloseReason, TickData
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.strategies.strategy import RUNNING_MODE_EXIT_ONLY, RUNNING_MODE_FULL
from tests.unit.conftest import published_trade_signals, published_trading_unlocks
from tests.unit.trading_service_helpers import make_mock_event_bus_service

# ============================================================================
# Helpers
# ============================================================================


def create_discovered_basket(
    assets: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "BNBUSDT"),
    cointegrating_vector: tuple[float, ...] = (1.0, -0.5, -0.5),
    spread_mean: float = 0.0,
    spread_std: float = 0.01,
    half_life_hours: float = 5.0,
    expires_at: datetime | None = None,
) -> DiscoveredBasket:
    """Create a DiscoveredBasket for testing."""
    now = datetime.now(timezone.utc)
    return DiscoveredBasket(
        assets=assets,
        cointegrating_vector=cointegrating_vector,
        spread_mean=spread_mean,
        spread_std=spread_std,
        half_life_hours=half_life_hours,
        trace_pvalue=0.03,
        correlation=0.85,
        discovered_at=now,
        expires_at=expires_at or now + timedelta(hours=48),
        lookback_days=30,
    )


def _make_tick(symbol: str, price: float) -> TickData:
    """Create a TickData with all required fields."""
    return TickData(
        symbol=symbol,
        price=price,
        volume=1.0,
        bid=price - 0.1,
        ask=price + 0.1,
        bid_volume=1.0,
        ask_volume=1.0,
    )


# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def config() -> BasketStrategyConfig:
    return BasketStrategyConfig(
        zscore_entry=2.0,
        zscore_exit=0.5,
        max_positions=1,
        commission_rate=0.0005,
        min_profit_margin_pct=0.003,
        log_interval=5.0,
    )


@pytest.fixture
def basket() -> DiscoveredBasket:
    return create_discovered_basket()


def _make_strategy(
    config: BasketStrategyConfig,
    *,
    position_crud: PositionCRUD | None = None,
    strategy_name: str = "basket_strategy",
) -> BasketStrategyService:
    """Build a basket strategy service with minimal mocked service deps."""
    pm = position_crud or AsyncMock(spec=PositionCRUD)
    return BasketStrategyService(
        strategy_name,
        config,
        position_crud=pm,
        event_bus_service=make_mock_event_bus_service(),
        db_pool=None,
    )


@pytest_asyncio.fixture
async def strategy(config, basket) -> BasketStrategyService:
    """Create a strategy with one basket loaded and price slots registered."""
    pm = AsyncMock(spec=PositionCRUD)
    pm.get_active_positions.return_value = []

    strat = _make_strategy(
        config,
        position_crud=pm,
    )

    # Manually inject the basket + price slots
    strat.basket_manager.add_basket(
        basket.assets, discovered=basket, expires_at=basket.expires_at
    )
    for asset in basket.assets:
        strat._register_symbol(asset)

    strat.start_listening()

    return strat


# ============================================================================
# Tests: Configuration
# ============================================================================


def test_config_defaults():
    """Test BasketStrategyConfig defaults."""
    cfg = BasketStrategyConfig()
    assert cfg.zscore_entry == 2.0
    assert cfg.zscore_exit == 0.5
    assert cfg.zscore_stop is None
    assert cfg.zscore_stop_min_headroom == 0.4
    assert cfg.zscore_adverse_expansion is None
    assert cfg.max_stop_loss_pct is None
    assert cfg.commission_rate == 0.0005


def test_strategy_name():
    """Test strategy_name is basket_strategy."""
    pm = AsyncMock(spec=PositionCRUD)
    strat = _make_strategy(BasketStrategyConfig(), position_crud=pm)
    assert strat.strategy_name == "basket_strategy"


# ============================================================================
# Tests: Hot-Path End-to-End (binding acceptance criterion)
# ============================================================================


@pytest.mark.asyncio
async def test_on_tick_to_process_end_to_end(strategy, basket):
    """THE binding test: on_tick → process_basket with a real price feed.

    This is the test that would have caught the old AttributeError bugs
    (get_current_price / get_prices did not exist on PriceTracker).
    The strategy must run the full hot path without crashing.
    """
    # Seed the latest price per asset
    prices_map = {"BTCUSDT": 40000.0, "ETHUSDT": 2500.0, "BNBUSDT": 300.0}
    for asset, price in prices_map.items():
        strategy.prices[asset] = price

    # Create a tick that triggers processing
    tick = _make_tick("BTCUSDT", 40000.0)

    # This must NOT raise — the old code raised AttributeError here
    await strategy.on_tick(tick)

    # Verify process_basket ran (get_active_positions was called)
    strategy.position_crud.get_active_positions.assert_called()


@pytest.mark.asyncio
async def test_on_tick_unknown_symbol_no_crash(strategy):
    """Tick for a symbol not in any basket is a no-op, not a crash."""
    tick = _make_tick("UNKNOWNUSDT", 1.0)
    # Should not raise (the symbol is not in prices)
    await strategy.on_tick(tick)


@pytest.mark.asyncio
async def test_on_tick_raises_on_error_not_swallowed(strategy, basket):
    """on_tick must NOT swallow exceptions silently (AGENTS.md anti-pattern).

    The old MultivariantStrategy swallowed AttributeErrors with a bare
    logger.error — this test ensures the new strategy re-raises.
    """
    # Seed prices so _has_sufficient_data returns True
    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    # Make position_crud raise to simulate a hot-path error
    strategy.position_crud.get_active_positions = AsyncMock(
        side_effect=RuntimeError("DB connection lost")
    )

    tick = _make_tick("BTCUSDT", 40000.0)

    # The error must propagate, not be swallowed
    with pytest.raises(RuntimeError, match="DB connection lost"):
        await strategy.on_tick(tick)


# ============================================================================
# Tests: Z-Score Computation (price-level spread)
# ============================================================================


@pytest.mark.asyncio
async def test_process_basket_computes_spread(strategy, basket):
    """process_basket computes spread = w · log(prices) and z-scores it."""
    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    # Should run without error and compute the spread
    await strategy.process_basket(basket)

    # get_active_positions called (the exit path ran)
    strategy.position_crud.get_active_positions.assert_called()


# ============================================================================
# Tests: Entry Logic
# ============================================================================


@pytest.mark.asyncio
async def test_entry_opens_position_on_high_zscore(strategy, basket):
    """Entry when |z| > zscore_entry + profitability."""

    # Set spread_std small so a small price deviation → large z
    state = strategy._baskets[basket.assets]
    state.spread_std = 0.001
    state.spread_mean = 0.0

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    # Push BTC price up to create a spread deviation
    strategy.prices["BTCUSDT"] = 42000.0

    await strategy.process_basket(basket)

    # A signal should have been published (OPEN)
    signals = published_trade_signals()
    assert signals
    signal_dict = signals[-1]
    assert signal_dict["signal_type"] == "OPEN"
    assert len(signal_dict["legs"]) == 3


@pytest.mark.asyncio
async def test_entry_skipped_when_capacity_full(strategy, basket):
    """Entry skipped when n_active >= max_positions."""
    strategy.config.max_positions = 0  # No capacity

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket)

    # No signal published (capacity full)
    assert not published_trade_signals()


@pytest.mark.asyncio
async def test_entry_skipped_when_zscore_below_threshold(strategy, basket):
    """Entry skipped when |z| <= zscore_entry."""
    # Set spread_mean to match current prices → z ≈ 0
    w = np.array(basket.cointegrating_vector)
    log_prices = np.log([40000.0, 2500.0, 300.0])
    state = strategy._baskets[basket.assets]
    state.spread_mean = float(w @ log_prices)
    state.spread_std = 0.01

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket)

    # No signal published (z-score below threshold)
    assert not published_trade_signals()


# ============================================================================
# Tests: Exit Logic
# ============================================================================


@pytest.mark.asyncio
async def test_exit_closes_position_on_mean_reversion(strategy, basket):
    """Exit when |z| < zscore_exit (mean reversion)."""

    # Create a mock open position for this basket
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
        _mock_leg("BNBUSDT", "SHORT"),
    ]
    position.metadata = {"basket_assets": list(basket.assets)}

    strategy.position_crud.get_active_positions.return_value = [position]

    # Set spread_mean to match current prices → z ≈ 0 < zscore_exit
    w = np.array(basket.cointegrating_vector)
    log_prices = np.log([40000.0, 2500.0, 300.0])
    state = strategy._baskets[basket.assets]
    state.spread_mean = float(w @ log_prices)
    state.spread_std = 0.01

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket)

    # A CLOSE signal should have been published
    signals = published_trade_signals()
    assert signals
    signal_dict = signals[-1]
    assert signal_dict["signal_type"] == "CLOSE"
    assert signal_dict["metadata"]["reason"] == "MEAN_REVERSION"


@pytest.mark.asyncio
async def test_exit_closes_position_on_zscore_stop(strategy, basket):
    """Exit when |z| >= zscore_stop (spread expanded against the trade)."""
    strategy.config.zscore_stop = 3.2

    def _mock_leg(symbol, side):
        leg = MagicMock(symbol=symbol, side=side)
        leg.id = f"leg_{symbol}"
        leg.quantity = 0.01
        leg.current_price = 40000.0 if symbol == "BTCUSDT" else 2500.0
        leg.entry_price = leg.current_price
        return leg

    position = MagicMock(spec=Position)
    position.id = "test_pos_zstop"
    position.legs = [
        _mock_leg("BTCUSDT", "LONG"),
        _mock_leg("ETHUSDT", "SHORT"),
        _mock_leg("BNBUSDT", "SHORT"),
    ]
    position.metadata = {"basket_assets": list(basket.assets)}

    strategy.position_crud.get_active_positions.return_value = [position]

    w = np.array(basket.cointegrating_vector)
    log_prices = np.log([40000.0, 2500.0, 300.0])
    state = strategy._baskets[basket.assets]
    state.spread_std = 0.01
    # z = (spread - mean) / std = 4.0 >= 3.2
    state.spread_mean = float(w @ log_prices) - 4.0 * state.spread_std

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket)

    signals = published_trade_signals()
    assert signals
    signal_dict = signals[-1]
    assert signal_dict["signal_type"] == "CLOSE"
    assert signal_dict["metadata"]["reason"] == "ZSCORE_STOP"
    assert strategy._baskets[basket.assets].expires_at <= datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_entry_skipped_when_zscore_past_stop(strategy, basket):
    """Do not enter a basket whose live |z| is already past zscore_stop."""
    strategy.config.zscore_stop = 3.2
    strategy.position_crud.get_active_positions.return_value = []

    w = np.array(basket.cointegrating_vector)
    log_prices = np.log([40000.0, 2500.0, 300.0])
    state = strategy._baskets[basket.assets]
    state.spread_std = 0.01
    state.spread_mean = float(w @ log_prices) - 4.0 * state.spread_std

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket)

    assert not published_trade_signals()


@pytest.mark.asyncio
async def test_entry_skipped_when_insufficient_zscore_headroom(strategy, basket):
    """Refuse entry when |z| is under stop but closer than min headroom.

    Reproduces live 4c8396ac: z=3.497 with stop=3.5 → 0.003σ room → instant
    ZSCORE_STOP.
    """
    strategy.config.zscore_entry = 2.5
    strategy.config.zscore_stop = 3.5
    strategy.config.zscore_stop_min_headroom = 0.4
    strategy.config.backoff_entry_sec = 0
    strategy.position_crud.get_active_positions.return_value = []

    prices = np.array([100.0, 50.0, 30.0])
    await strategy._manage_entries(3.497, basket, prices, 0)

    assert not published_trade_signals()


@pytest.mark.asyncio
async def test_entry_allowed_when_zscore_headroom_sufficient(
    strategy, basket, mocker
):
    """Entry proceeds when stop - |z| >= zscore_stop_min_headroom."""
    strategy.config.zscore_entry = 2.5
    strategy.config.zscore_stop = 3.5
    strategy.config.zscore_stop_min_headroom = 0.4
    strategy.config.backoff_entry_sec = 0
    strategy.position_crud.get_active_positions.return_value = []
    mocker.patch.object(strategy, "_is_profitable", return_value=True)

    prices = np.array([100.0, 50.0, 30.0])
    # headroom = 3.5 - 2.8 = 0.7 >= 0.4
    await strategy._manage_entries(2.8, basket, prices, 0)

    signals = published_trade_signals()
    assert signals
    assert signals[-1]["signal_type"] == "OPEN"


@pytest.mark.asyncio
async def test_exit_closes_on_adverse_z_expansion(strategy, basket):
    """Exit when z moves against entry by zscore_adverse_expansion."""
    strategy.config.zscore_stop = 3.5
    strategy.config.zscore_adverse_expansion = 0.8

    def _mock_leg(symbol, side):
        leg = MagicMock(symbol=symbol, side=side)
        leg.id = f"leg_{symbol}"
        leg.quantity = 0.01
        leg.current_price = 40000.0 if symbol == "BTCUSDT" else 2500.0
        leg.entry_price = leg.current_price
        return leg

    position = MagicMock(spec=Position)
    position.id = "test_pos_adverse"
    position.legs = [
        _mock_leg("BTCUSDT", "LONG"),
        _mock_leg("ETHUSDT", "SHORT"),
        _mock_leg("BNBUSDT", "SHORT"),
    ]
    position.metadata = {
        "basket_assets": list(basket.assets),
        "z_score_at_entry": 2.2,
    }

    strategy.position_crud.get_active_positions.return_value = [position]

    w = np.array(basket.cointegrating_vector)
    log_prices = np.log([40000.0, 2500.0, 300.0])
    state = strategy._baskets[basket.assets]
    state.spread_std = 0.01
    # z = +3.05 → +0.85 from entry +2.2 (below absolute cap 3.5)
    state.spread_mean = float(w @ log_prices) - 3.05 * state.spread_std

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket)

    signals = published_trade_signals()
    assert signals
    assert signals[-1]["metadata"]["reason"] == "ZSCORE_STOP"


@pytest.mark.asyncio
async def test_exit_uses_entry_basket_z_not_global(strategy, basket):
    """Exit checks the entry basket's z, not a global max (ADR-016 D3).

    A position opened on basket A should exit when basket A's z
    reverts, not be held open by basket B diverging.
    """
    basket_a = basket
    basket_b = create_discovered_basket(
        assets=("SOLUSDT", "ADAUSDT", "DOGEUSDT"),
        cointegrating_vector=(1.0, -0.5, -0.5),
    )
    strategy.basket_manager.add_basket(
        basket_b.assets, discovered=basket_b, expires_at=basket_b.expires_at
    )
    for asset in basket_b.assets:
        strategy._register_symbol(asset)

    # Position open on basket_a only
    def _mock_leg(symbol, side):
        leg = MagicMock(symbol=symbol, side=side)
        leg.id = f"leg_{symbol}"
        leg.quantity = 0.01
        leg.current_price = 40000.0 if symbol == "BTCUSDT" else 2500.0
        leg.entry_price = leg.current_price
        return leg

    position = MagicMock(spec=Position)
    position.id = "pos_a"
    position.legs = [_mock_leg("BTCUSDT", "LONG")]
    position.metadata = {"basket_assets": list(basket_a.assets)}

    strategy.position_crud.get_active_positions.return_value = [position]

    # Basket A: z reverted (mean matches prices) → should exit
    w_a = np.array(basket_a.cointegrating_vector)
    log_prices_a = np.log([40000.0, 2500.0, 300.0])
    state = strategy._baskets[basket_a.assets]
    state.spread_mean = float(w_a @ log_prices_a)
    state.spread_std = 0.01

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket_a)

    # CLOSE signal for basket_a's position
    assert published_trade_signals()
    signal_dict = published_trade_signals()[-1]
    assert signal_dict["signal_type"] == "CLOSE"


# ============================================================================
# Tests: Hedge-Ratio Leg Sizing
# ============================================================================


@pytest.mark.asyncio
async def test_open_position_legs_use_cointegrating_vector(strategy, basket):
    """Legs are sized by |w_i| (cointegrating vector weights)."""

    state = strategy._baskets[basket.assets]
    state.spread_std = 0.001
    state.spread_mean = 0.0

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    strategy.prices["BTCUSDT"] = 42000.0

    await strategy.process_basket(basket)

    signal_dict = published_trade_signals()[-1]

    # All 3 legs present (w = [1.0, -0.5, -0.5], all non-negligible)
    assert len(signal_dict["legs"]) == 3

    # Ratios are budget fractions: |w_i| / Σ|w_j| (sums to 1)
    w = basket.cointegrating_vector
    total_abs_w = sum(abs(x) for x in w)
    legs_by_symbol = {leg["symbol"]: leg for leg in signal_dict["legs"]}
    for i, asset in enumerate(basket.assets):
        expected = abs(w[i]) / total_abs_w
        assert abs(legs_by_symbol[asset]["ratio"] - expected) < 1e-6


# ============================================================================
# Tests: Commission Formula
# ============================================================================


def test_commission_formula(strategy, basket):
    """Expected profit % vs commission + margin."""
    w = np.array(basket.cointegrating_vector)
    total_abs_w = float(np.sum(np.abs(w)))
    total_commission_pct = 2 * strategy.config.commission_rate
    min_required = total_commission_pct + strategy.config.min_profit_margin_pct

    z = 3.0
    z_change = abs(z) - strategy.config.zscore_exit
    expected_spread_change = z_change * basket.spread_std
    expected_profit_pct = expected_spread_change / total_abs_w

    result = strategy._is_profitable(z, basket)
    if expected_profit_pct > min_required:
        assert result is True
    else:
        assert result is False


# ============================================================================
# Tests: _is_profitable verification
# ============================================================================


def test_is_profitable_clearly_profitable(strategy, basket):
    """High z + high spread_std → comfortably above commission + margin."""
    w = np.array(basket.cointegrating_vector)
    total_abs_w = float(np.sum(np.abs(w)))
    min_required = (
        2 * strategy.config.commission_rate + strategy.config.min_profit_margin_pct
    )

    z = 4.0  # large deviation
    z_change = abs(z) - strategy.config.zscore_exit  # 3.5
    basket.spread_std = 0.05  # high volatility spread

    expected_profit_pct = z_change * basket.spread_std / total_abs_w
    assert expected_profit_pct > min_required * 5  # comfortably above

    assert strategy._is_profitable(z, basket) is True


def test_is_profitable_clearly_unprofitable(strategy, basket):
    """Low z + low spread_std → below commission + margin."""
    w = np.array(basket.cointegrating_vector)
    total_abs_w = float(np.sum(np.abs(w)))
    min_required = (
        2 * strategy.config.commission_rate + strategy.config.min_profit_margin_pct
    )

    z = 2.0
    z_change = abs(z) - strategy.config.zscore_exit  # 1.5
    basket.spread_std = 0.0005

    expected_profit_pct = z_change * basket.spread_std / total_abs_w
    assert expected_profit_pct < min_required * 0.5  # well below

    assert strategy._is_profitable(z, basket) is False


def test_is_profitable_negative_z(strategy, basket):
    """Negative z behaves identically to positive z (uses abs(z))."""
    w = np.array(basket.cointegrating_vector)
    total_abs_w = float(np.sum(np.abs(w)))
    min_required = (
        2 * strategy.config.commission_rate + strategy.config.min_profit_margin_pct
    )

    z_neg = -3.0
    z_pos = 3.0
    basket.spread_std = 0.02

    z_change = abs(z_neg) - strategy.config.zscore_exit
    expected_profit_pct = z_change * basket.spread_std / total_abs_w
    assert expected_profit_pct > min_required

    assert strategy._is_profitable(z_neg, basket) is True
    assert strategy._is_profitable(z_pos, basket) is True


def test_is_profitable_at_entry_threshold(strategy, basket):
    """At exactly zscore_entry, profitability depends on spread_std."""
    w = np.array(basket.cointegrating_vector)
    total_abs_w = float(np.sum(np.abs(w)))
    min_required = (
        2 * strategy.config.commission_rate + strategy.config.min_profit_margin_pct
    )
    z_change = strategy.config.zscore_entry - strategy.config.zscore_exit  # 1.5

    # With spread_std large enough to be profitable
    basket.spread_std = 0.01
    pct_high = z_change * basket.spread_std / total_abs_w
    assert pct_high > min_required
    assert strategy._is_profitable(strategy.config.zscore_entry, basket) is True

    # With spread_std too small
    basket.spread_std = 0.001
    pct_low = z_change * basket.spread_std / total_abs_w
    assert pct_low < min_required
    assert strategy._is_profitable(strategy.config.zscore_entry, basket) is False


def test_is_profitable_different_basket_sizes():
    """Baskets with more legs have larger Σ|w|, diluting the expected profit %."""
    config = BasketStrategyConfig(
        commission_rate=0.0005,
        min_profit_margin_pct=0.001,
    )
    pm = AsyncMock(spec=PositionCRUD)
    pm.get_active_positions.return_value = []
    strat = _make_strategy(config, position_crud=pm)

    z = 3.0

    # 2-asset basket: w = (1, -1) → Σ|w| = 2.0
    basket2 = create_discovered_basket(
        assets=("A", "B"),
        cointegrating_vector=(1.0, -1.0),
        spread_std=0.0025,
    )
    # expected_profit_pct = 2.5 * 0.0025 / 2.0 = 0.003125 (0.3125%)
    # min_required = 2 * 0.0005 + 0.001 = 0.002 (0.2%)
    # 0.3125% > 0.2% → profitable
    assert strat._is_profitable(z, basket2) is True

    # 4-asset basket: w = (1, -1, 1, -1) → Σ|w| = 4.0
    basket4 = create_discovered_basket(
        assets=("A", "B", "C", "D"),
        cointegrating_vector=(1.0, -1.0, 1.0, -1.0),
        spread_std=0.0025,
    )
    # expected_profit_pct = 2.5 * 0.0025 / 4.0 = 0.0015625 (0.15625%)
    # min_required = 0.002 (0.2%)
    # 0.15625% < 0.2% → not profitable
    assert strat._is_profitable(z, basket4) is False


def test_is_profitable_zero_abs_w(strategy, basket):
    """Basket with all-zero cointegrating vector → not profitable."""
    basket.cointegrating_vector = (0.0, 0.0, 0.0)
    assert strategy._is_profitable(3.0, basket) is False


def test_is_profitable_commission_edge(strategy, basket):
    """Commission alone (without margin) can eat all expected profit."""
    w = np.array(basket.cointegrating_vector)
    total_abs_w = float(np.sum(np.abs(w)))
    min_required = (
        2 * strategy.config.commission_rate + strategy.config.min_profit_margin_pct
    )

    # Set spread_std so expected_profit_pct is between
    # 2 * commission_rate and (2 * commission_rate + margin)
    z_change = 3.0 - strategy.config.zscore_exit  # 2.5

    # expected_profit_pct = 2.5 * spread_std / 2.0
    # We want: 2 * cr < expected < 2 * cr + margin
    # 2 * 0.0005 = 0.001 < 2.5 * ss / 2.0 < 0.001 + 0.003 = 0.004
    # 0.001 < 1.25 * ss < 0.004
    # 0.0008 < ss < 0.0032
    basket.spread_std = 0.002  # 1.25 * 0.002 = 0.0025 → between 0.001 and 0.004
    expected_pct = z_change * basket.spread_std / total_abs_w

    assert 2 * strategy.config.commission_rate < expected_pct < min_required
    # Covers commission but not margin
    assert strategy._is_profitable(3.0, basket) is False


# ============================================================================
# Tests: Metrics
# ============================================================================


@pytest.mark.asyncio
async def test_get_metrics(strategy, basket):
    """Test metrics retrieval.

    The shared status view renders the pause level + last-tick times
    for baskets too. The basket strategy used to omit ``pause_label`` /
    ``entries_paused`` / ``exits_paused`` / ``last_tick_per_symbol``;
    those were added so the status view can render them.
    """
    metrics = strategy.get_metrics()
    assert metrics["strategy"] == "basket_strategy"
    assert metrics["active_baskets"] == 1
    assert len(metrics["basket_assets"]) == 1
    assert metrics["basket_assets"][0] == list(basket.assets)
    # Per-basket expiry keyed by the display label (A/B/C), ISO-formatted.
    label = "/".join(basket.assets)
    assert metrics["basket_expiry"][label] == basket.expires_at.isoformat()
    assert metrics["running_mode"] == RUNNING_MODE_FULL
    assert metrics["running_mode_label"] == "Full"
    # last_tick_per_symbol present for every tracked asset (None until a tick)
    assert set(metrics["last_tick_per_symbol"]) == set(basket.assets)
    for val in metrics["last_tick_per_symbol"].values():
        assert val is None


def test_get_metrics_reflects_running_mode(strategy):
    """get_metrics must reflect exit-only running mode."""
    strategy.run_exit_only()
    metrics = strategy.get_metrics()
    assert metrics["running_mode"] == RUNNING_MODE_EXIT_ONLY
    assert metrics["running_mode_label"] == "Exit only"


# ============================================================================
# Tests: Symbol (un)registration
# ============================================================================


def test_unregister_symbol_drops_price_slot(strategy):
    """_unregister_symbol removes the symbol from the tracked price map."""
    symbol = next(iter(strategy.prices))

    strategy._unregister_symbol(symbol)

    assert symbol not in strategy.prices


# ============================================================================
# Tests: Basket Lifecycle
# ============================================================================


@pytest.mark.asyncio
async def test_on_baskets_updated_reloads_matching_strategy(strategy):
    """A baskets-updated event for this strategy triggers a DB reload."""
    strategy.reload_baskets = AsyncMock()

    await strategy._on_baskets_updated_event(
        {"data": json.dumps({"strategy_name": "basket_strategy"})}
    )

    strategy.reload_baskets.assert_awaited_once()


@pytest.mark.asyncio
async def test_on_baskets_updated_ignores_other_strategy(strategy):
    """Events for other strategies are ignored."""
    strategy.reload_baskets = AsyncMock()

    await strategy._on_baskets_updated_event(
        {"data": json.dumps({"strategy_name": "other_strategy"})}
    )

    strategy.reload_baskets.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_baskets_invalidated_expires_basket(strategy, basket):
    """A baskets-invalidate event soft-expires the named basket."""
    strategy.expire_basket = AsyncMock()

    await strategy._on_baskets_invalidate_event(
        {
            "data": json.dumps(
                {
                    "strategy_name": "basket_strategy",
                    "invalidated_baskets": [list(basket.assets)],
                }
            )
        }
    )

    strategy.expire_basket.assert_awaited_once_with(basket.assets)


@pytest.mark.asyncio
async def test_on_position_closed_expires_basket_on_stop_loss(strategy, basket):
    """Risk-manager STOP_LOSS_HIT soft-expires the basket."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "basket_assets": list(basket.assets),
        "triggered_by": "position_monitor",
        "reason": PositionCloseReason.STOP_LOSS_HIT,
    }

    expire_spy = AsyncMock(wraps=strategy.basket_manager.expire_basket)
    strategy.basket_manager.expire_basket = expire_spy  # type: ignore[method-assign]

    await strategy.on_position_closed(position)

    expire_spy.assert_awaited_once_with(basket.assets)
    assert not strategy.basket_manager.is_active(basket.assets)


@pytest.mark.asyncio
async def test_on_position_closed_expires_basket_on_holding_period(strategy, basket):
    """Risk-manager HOLDING_PERIOD_EXCEEDED soft-expires the basket."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "basket_assets": list(basket.assets),
        "triggered_by": "position_monitor",
        "reason": PositionCloseReason.HOLDING_PERIOD_EXCEEDED,
    }

    expire_spy = AsyncMock(wraps=strategy.basket_manager.expire_basket)
    strategy.basket_manager.expire_basket = expire_spy  # type: ignore[method-assign]

    await strategy.on_position_closed(position)

    expire_spy.assert_awaited_once_with(basket.assets)
    assert not strategy.basket_manager.is_active(basket.assets)


@pytest.mark.asyncio
async def test_on_position_closed_keeps_basket_on_trailing_stop(strategy, basket):
    """TRAILING_STOP_HIT does not expire the basket."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "basket_assets": list(basket.assets),
        "triggered_by": "position_monitor",
        "reason": PositionCloseReason.TRAILING_STOP_HIT,
    }

    expire_spy = AsyncMock(wraps=strategy.basket_manager.expire_basket)
    strategy.basket_manager.expire_basket = expire_spy  # type: ignore[method-assign]

    await strategy.on_position_closed(position)

    expire_spy.assert_not_awaited()
    assert strategy.basket_manager.is_active(basket.assets)


@pytest.mark.asyncio
async def test_on_position_closed_keeps_basket_on_take_profit(strategy, basket):
    """TAKE_PROFIT_HIT does not expire the basket."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "basket_assets": list(basket.assets),
        "triggered_by": "position_monitor",
        "reason": PositionCloseReason.TAKE_PROFIT_HIT,
    }

    expire_spy = AsyncMock(wraps=strategy.basket_manager.expire_basket)
    strategy.basket_manager.expire_basket = expire_spy  # type: ignore[method-assign]

    await strategy.on_position_closed(position)

    expire_spy.assert_not_awaited()
    assert strategy.basket_manager.is_active(basket.assets)


@pytest.mark.asyncio
async def test_on_position_closed_keeps_basket_on_profitable_holding(strategy, basket):
    """PROFITABLE_HOLDING_EXCEEDED does not expire the basket."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "basket_assets": list(basket.assets),
        "triggered_by": "position_monitor",
        "reason": PositionCloseReason.PROFITABLE_HOLDING_EXCEEDED,
    }

    expire_spy = AsyncMock(wraps=strategy.basket_manager.expire_basket)
    strategy.basket_manager.expire_basket = expire_spy  # type: ignore[method-assign]

    await strategy.on_position_closed(position)

    expire_spy.assert_not_awaited()
    assert strategy.basket_manager.is_active(basket.assets)


@pytest.mark.asyncio
async def test_on_position_closed_keeps_basket_on_mean_reversion(strategy, basket):
    """Strategy's own MEAN_REVERSION close does not expire the basket."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "basket_assets": list(basket.assets),
        "reason": "MEAN_REVERSION",
    }

    expire_spy = AsyncMock(wraps=strategy.basket_manager.expire_basket)
    strategy.basket_manager.expire_basket = expire_spy  # type: ignore[method-assign]

    await strategy.on_position_closed(position)

    expire_spy.assert_not_awaited()
    assert strategy.basket_manager.is_active(basket.assets)


@pytest.mark.asyncio
async def test_on_position_closed_keeps_basket_when_metadata_missing(strategy, basket):
    """A position without basket_assets metadata is ignored."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "triggered_by": "position_monitor",
        "reason": PositionCloseReason.STOP_LOSS_HIT,
    }

    expire_spy = AsyncMock(wraps=strategy.basket_manager.expire_basket)
    strategy.basket_manager.expire_basket = expire_spy  # type: ignore[method-assign]

    await strategy.on_position_closed(position)

    expire_spy.assert_not_awaited()
    assert strategy.basket_manager.is_active(basket.assets)


@pytest.mark.asyncio
async def test_on_position_closed_publishes_trading_unlock_on_risk_close(
    strategy, basket
):
    """Risk-manager-driven close must release the trading lock after expiry."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "basket_assets": list(basket.assets),
        "triggered_by": "position_monitor",
        "reason": PositionCloseReason.STOP_LOSS_HIT,
    }

    await strategy.on_position_closed(position)

    unlocks = published_trading_unlocks()
    assert len(unlocks) == 1
    assert unlocks[0]["strategy"] == strategy.strategy_name


@pytest.mark.asyncio
async def test_on_position_closed_does_not_publish_trading_unlock_on_normal_close(
    strategy, basket
):
    """Normal strategy close must not publish a trading:unlock event."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "basket_assets": list(basket.assets),
        "reason": "MEAN_REVERSION",
    }

    await strategy.on_position_closed(position)

    publisher_calls = [c for c in published_trading_unlocks()]
    assert len(publisher_calls) == 0


# ============================================================================
# Tests: Sufficient Data
# ============================================================================


@pytest.mark.asyncio
async def test_insufficient_data_skips_processing(strategy, basket):
    """Processing skipped when a tracked asset has no price yet."""
    # Don't seed prices → _has_sufficient_data returns False
    tick = _make_tick("BTCUSDT", 40000.0)
    await strategy.on_tick(tick)
    # get_active_positions NOT called (processing skipped)
    strategy.position_crud.get_active_positions.assert_not_called()


# ============================================================================
# Tests: Running modes
# ============================================================================


class TestRunningMode:
    def test_default_running_mode_is_full(self, config):
        pm = AsyncMock(spec=PositionCRUD)
        s = _make_strategy(config, position_crud=pm)
        s.start_listening()
        assert s.running_mode == RUNNING_MODE_FULL
        assert s.can_open_positions is True
        assert s.can_close_positions is True

    def test_run_exit_only_blocks_entries(self, strategy):
        s = strategy
        s.run_exit_only()
        assert s.running_mode == RUNNING_MODE_EXIT_ONLY
        assert s.can_open_positions is False
        assert s.can_close_positions is True

    def test_run_full_restores_entries(self, strategy):
        s = strategy
        s.run_exit_only()
        s.run_full()
        assert s.running_mode == RUNNING_MODE_FULL
        assert s.can_open_positions is True

    @pytest.mark.asyncio
    async def test_process_basket_in_exit_only_skips_open_position(
        self, strategy, basket
    ):
        s = strategy
        prices_map = {"BTCUSDT": 42000.0, "ETHUSDT": 2500.0, "BNBUSDT": 300.0}
        for asset, price in prices_map.items():
            s.prices[asset] = price

        s.position_crud.get_active_positions = AsyncMock(return_value=[])
        s.run_exit_only()
        await s.process_basket(basket)

        s.position_crud.get_active_positions.assert_called_once()
        assert not published_trade_signals()

    @pytest.mark.asyncio
    async def test_process_basket_in_exit_only_still_closes_positions(
        self, strategy, basket
    ):
        s = strategy
        prices_map = {"BTCUSDT": 40000.0, "ETHUSDT": 2500.0, "BNBUSDT": 300.0}
        for asset, price in prices_map.items():
            s.prices[asset] = price

        w = np.array(basket.cointegrating_vector)
        log_prices = np.log([40000.0, 2500.0, 300.0])
        state = s._baskets[basket.assets]
        state.spread_mean = float(w @ log_prices)
        state.spread_std = 0.01

        def _mock_leg(symbol, side):
            leg = MagicMock(symbol=symbol, side=side)
            leg.id = f"leg_{symbol}"
            leg.quantity = 0.01
            leg.current_price = 40000.0 if symbol == "BTCUSDT" else 2500.0
            leg.entry_price = leg.current_price
            return leg

        mock_pos = MagicMock(spec=Position)
        mock_pos.id = "test-pos"
        mock_pos.legs = [
            _mock_leg("BTCUSDT", "LONG"),
            _mock_leg("ETHUSDT", "SHORT"),
            _mock_leg("BNBUSDT", "SHORT"),
        ]
        mock_pos.metadata = {"basket_assets": list(basket.assets)}
        s.position_crud.get_active_positions = AsyncMock(return_value=[mock_pos])

        s.run_exit_only()
        await s.process_basket(basket)

        assert len(published_trade_signals()) == 1
        published_data = json.dumps(published_trade_signals()[-1])
        signal_dict = json.loads(published_data)
        assert signal_dict["signal_type"] == "CLOSE"

    def test_start_listening_resets_to_full_mode(self, strategy):
        s = strategy
        s.run_exit_only()
        s.start_listening()
        assert s.running_mode == RUNNING_MODE_FULL
