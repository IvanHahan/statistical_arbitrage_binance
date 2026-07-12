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

from src.basket_discovery.models import BasketDiscoveryConfig, DiscoveredBasket
from src.domain import Position, PositionCloseReason, TickData
from src.position_manager import BasePositionManager
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.strategies.base_strategy import PauseLevel
from src.streams.publisher import BasePublisher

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
        basket_capital_usd=1000.0,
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
    position_manager: BasePositionManager | None = None,
    publisher: BasePublisher | None = None,
    strategy_name: str = "basket_strategy",
) -> BasketStrategyService:
    """Build a basket strategy service with minimal mocked service deps."""
    pm = position_manager or AsyncMock(spec=BasePositionManager)
    return BasketStrategyService(
        strategy_name,
        config,
        position_manager=pm,
        consumer=None,  # type: ignore[arg-type]
        publisher=publisher,  # type: ignore[arg-type]
        db_pool=None,
        exchange_client=MagicMock(),
        process_pool=MagicMock(),
        scheduler=MagicMock(),
        discovery_config=BasketDiscoveryConfig(basket_size=3),
    )


@pytest_asyncio.fixture
async def strategy(config, basket) -> BasketStrategyService:
    """Create a strategy with one basket loaded and price slots registered."""
    pm = AsyncMock(spec=BasePositionManager)
    pm.get_active_positions.return_value = []

    publisher = AsyncMock(spec=BasePublisher)

    strat = _make_strategy(
        config,
        position_manager=pm,
        publisher=publisher,
    )

    # Manually inject the basket + price slots
    strat.basket_manager.add_basket(
        basket.assets, discovered=basket, expires_at=basket.expires_at
    )
    for asset in basket.assets:
        strat._register_symbol(asset)

    return strat


# ============================================================================
# Tests: Configuration
# ============================================================================


def test_config_defaults():
    """Test BasketStrategyConfig defaults."""
    cfg = BasketStrategyConfig()
    assert cfg.zscore_entry == 2.0
    assert cfg.zscore_exit == 0.5
    assert cfg.basket_capital_usd == 1000.0
    assert cfg.commission_rate == 0.0005


def test_strategy_name():
    """Test strategy_name is basket_strategy."""
    pm = AsyncMock(spec=BasePositionManager)
    strat = _make_strategy(BasketStrategyConfig(), position_manager=pm)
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
    strategy.position_manager.get_active_positions.assert_called()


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

    # Make position_manager raise to simulate a hot-path error
    strategy.position_manager.get_active_positions = AsyncMock(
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
    strategy.position_manager.get_active_positions.assert_called()


# ============================================================================
# Tests: Entry Logic
# ============================================================================


@pytest.mark.asyncio
async def test_entry_opens_position_on_high_zscore(strategy, basket):
    """Entry when |z| > zscore_entry + profitability."""

    # Set spread_std small so a small price deviation → large z
    state = strategy._baskets[basket.assets]
    state.metadata.spread_std = 0.001  # type: ignore[union-attr]
    state.metadata.spread_mean = 0.0  # type: ignore[union-attr]

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    # Push BTC price up to create a spread deviation
    strategy.prices["BTCUSDT"] = 42000.0

    await strategy.process_basket(basket)

    # A signal should have been published (OPEN)
    assert strategy.publisher.publish.called
    call_args = strategy.publisher.publish.call_args[0]
    assert "signals:basket_strategy" in call_args[0]
    signal_json = call_args[1]["data"]
    signal_dict = json.loads(signal_json)
    assert signal_dict["signal_type"] == "OPEN"
    assert len(signal_dict["legs"]) == 3


@pytest.mark.asyncio
async def test_entry_skipped_when_capacity_full(strategy, basket):
    """Entry skipped when n_active >= max_positions."""
    strategy.max_positions = 0  # No capacity

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket)

    # No signal published (capacity full)
    strategy.publisher.publish.assert_not_called()


@pytest.mark.asyncio
async def test_entry_skipped_when_zscore_below_threshold(strategy, basket):
    """Entry skipped when |z| <= zscore_entry."""
    # Set spread_mean to match current prices → z ≈ 0
    w = np.array(basket.cointegrating_vector)
    log_prices = np.log([40000.0, 2500.0, 300.0])
    state = strategy._baskets[basket.assets]
    state.metadata.spread_mean = float(w @ log_prices)  # type: ignore[union-attr]
    state.metadata.spread_std = 0.01  # type: ignore[union-attr]

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket)

    # No signal published (z-score below threshold)
    strategy.publisher.publish.assert_not_called()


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

    strategy.position_manager.get_active_positions.return_value = [position]

    # Set spread_mean to match current prices → z ≈ 0 < zscore_exit
    w = np.array(basket.cointegrating_vector)
    log_prices = np.log([40000.0, 2500.0, 300.0])
    state = strategy._baskets[basket.assets]
    state.metadata.spread_mean = float(w @ log_prices)  # type: ignore[union-attr]
    state.metadata.spread_std = 0.01  # type: ignore[union-attr]

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket)

    # A CLOSE signal should have been published
    assert strategy.publisher.publish.called
    call_args = strategy.publisher.publish.call_args[0]
    signal_json = call_args[1]["data"]
    signal_dict = json.loads(signal_json)
    assert signal_dict["signal_type"] == "CLOSE"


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

    strategy.position_manager.get_active_positions.return_value = [position]

    # Basket A: z reverted (mean matches prices) → should exit
    w_a = np.array(basket_a.cointegrating_vector)
    log_prices_a = np.log([40000.0, 2500.0, 300.0])
    state = strategy._baskets[basket_a.assets]
    state.metadata.spread_mean = float(w_a @ log_prices_a)  # type: ignore[union-attr]
    state.metadata.spread_std = 0.01  # type: ignore[union-attr]

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    await strategy.process_basket(basket_a)

    # CLOSE signal for basket_a's position
    assert strategy.publisher.publish.called
    signal_json = strategy.publisher.publish.call_args[0][1]["data"]
    signal_dict = json.loads(signal_json)
    assert signal_dict["signal_type"] == "CLOSE"


# ============================================================================
# Tests: Hedge-Ratio Leg Sizing
# ============================================================================


@pytest.mark.asyncio
async def test_open_position_legs_use_cointegrating_vector(strategy, basket):
    """Legs are sized by |w_i| (cointegrating vector weights)."""

    state = strategy._baskets[basket.assets]
    state.metadata.spread_std = 0.001  # type: ignore[union-attr]
    state.metadata.spread_mean = 0.0  # type: ignore[union-attr]

    for asset, price in [("BTCUSDT", 40000.0), ("ETHUSDT", 2500.0), ("BNBUSDT", 300.0)]:
        strategy.prices[asset] = price

    strategy.prices["BTCUSDT"] = 42000.0

    await strategy.process_basket(basket)

    signal_json = strategy.publisher.publish.call_args[0][1]["data"]
    signal_dict = json.loads(signal_json)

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
    total_commission_pct = 2 * strategy.commission_rate
    min_required = total_commission_pct + strategy.min_profit_margin_pct

    z = 3.0
    z_change = abs(z) - strategy.zscore_exit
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
    min_required = 2 * strategy.commission_rate + strategy.min_profit_margin_pct

    z = 4.0   # large deviation
    z_change = abs(z) - strategy.zscore_exit  # 3.5
    basket.spread_std = 0.05  # high volatility spread

    expected_profit_pct = z_change * basket.spread_std / total_abs_w
    assert expected_profit_pct > min_required * 5  # comfortably above

    assert strategy._is_profitable(z, basket) is True


def test_is_profitable_clearly_unprofitable(strategy, basket):
    """Low z + low spread_std → below commission + margin."""
    w = np.array(basket.cointegrating_vector)
    total_abs_w = float(np.sum(np.abs(w)))
    min_required = 2 * strategy.commission_rate + strategy.min_profit_margin_pct

    z = 2.0
    z_change = abs(z) - strategy.zscore_exit  # 1.5
    basket.spread_std = 0.0005

    expected_profit_pct = z_change * basket.spread_std / total_abs_w
    assert expected_profit_pct < min_required * 0.5  # well below

    assert strategy._is_profitable(z, basket) is False


def test_is_profitable_negative_z(strategy, basket):
    """Negative z behaves identically to positive z (uses abs(z))."""
    w = np.array(basket.cointegrating_vector)
    total_abs_w = float(np.sum(np.abs(w)))
    min_required = 2 * strategy.commission_rate + strategy.min_profit_margin_pct

    z_neg = -3.0
    z_pos = 3.0
    basket.spread_std = 0.02

    z_change = abs(z_neg) - strategy.zscore_exit
    expected_profit_pct = z_change * basket.spread_std / total_abs_w
    assert expected_profit_pct > min_required

    assert strategy._is_profitable(z_neg, basket) is True
    assert strategy._is_profitable(z_pos, basket) is True


def test_is_profitable_at_entry_threshold(strategy, basket):
    """At exactly zscore_entry, profitability depends on spread_std."""
    w = np.array(basket.cointegrating_vector)
    total_abs_w = float(np.sum(np.abs(w)))
    min_required = 2 * strategy.commission_rate + strategy.min_profit_margin_pct
    z_change = strategy.zscore_entry - strategy.zscore_exit  # 1.5

    # With spread_std large enough to be profitable
    basket.spread_std = 0.01
    pct_high = z_change * basket.spread_std / total_abs_w
    assert pct_high > min_required
    assert strategy._is_profitable(strategy.zscore_entry, basket) is True

    # With spread_std too small
    basket.spread_std = 0.001
    pct_low = z_change * basket.spread_std / total_abs_w
    assert pct_low < min_required
    assert strategy._is_profitable(strategy.zscore_entry, basket) is False


def test_is_profitable_different_basket_sizes():
    """Baskets with more legs have larger Σ|w|, diluting the expected profit %."""
    config = BasketStrategyConfig(
        commission_rate=0.0005,
        min_profit_margin_pct=0.001,
    )
    pm = AsyncMock(spec=BasePositionManager)
    pm.get_active_positions.return_value = []
    strat = _make_strategy(config, position_manager=pm)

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
    min_required = 2 * strategy.commission_rate + strategy.min_profit_margin_pct

    # Set spread_std so expected_profit_pct is between
    # 2 * commission_rate and (2 * commission_rate + margin)
    z_change = 3.0 - strategy.zscore_exit  # 2.5

    # expected_profit_pct = 2.5 * spread_std / 2.0
    # We want: 2 * cr < expected < 2 * cr + margin
    # 2 * 0.0005 = 0.001 < 2.5 * ss / 2.0 < 0.001 + 0.003 = 0.004
    # 0.001 < 1.25 * ss < 0.004
    # 0.0008 < ss < 0.0032
    basket.spread_std = 0.002  # 1.25 * 0.002 = 0.0025 → between 0.001 and 0.004
    expected_pct = z_change * basket.spread_std / total_abs_w

    assert 2 * strategy.commission_rate < expected_pct < min_required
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
    # Pause-level state (read by _format_strategy_status for both strategies)
    assert metrics["pause_level"] == PauseLevel.NONE.value
    assert metrics["pause_label"] == "Full"
    assert metrics["entries_paused"] is False
    assert metrics["exits_paused"] is False
    # last_tick_per_symbol present for every tracked asset (None until a tick)
    assert set(metrics["last_tick_per_symbol"]) == set(basket.assets)
    for val in metrics["last_tick_per_symbol"].values():
        assert val is None


def test_get_metrics_reflects_pause_level(strategy):
    """get_metrics must reflect a non-NONE pause level (regression)."""
    strategy.set_pause_level(PauseLevel.ENTRIES_AND_EXITS)
    metrics = strategy.get_metrics()
    assert metrics["pause_level"] == PauseLevel.ENTRIES_AND_EXITS.value
    assert metrics["entries_paused"] is True
    assert metrics["exits_paused"] is True


# ============================================================================
# Tests: Symbol (un)registration
# ============================================================================


def test_unregister_symbol_passes_callback(strategy):
    """_unregister_symbol must pass on_tick to unregister_callback.

    Regression: basket called unregister_callback(stream_key) without
    the callback, but BaseConsumer.unregister_callback requires it as a
    positional arg -- so every symbol drop raised TypeError at runtime.
    """
    consumer = MagicMock()
    strategy.consumer = consumer
    symbol = next(iter(strategy.prices))

    strategy._unregister_symbol(symbol)

    consumer.unregister_callback.assert_called_once()
    args, _ = consumer.unregister_callback.call_args
    assert args[0] == f"market_data:{symbol}"
    assert args[1] == strategy.on_tick
    assert symbol not in strategy.prices


# ============================================================================
# Tests: Basket Lifecycle
# ============================================================================


@pytest.mark.asyncio
async def test_on_discovered_baskets_updates_state(strategy):
    """on_discovered_baskets persists + updates in-memory state."""
    new_basket = create_discovered_basket(
        assets=("SOLUSDT", "ADAUSDT", "DOGEUSDT"),
    )
    event = {
        "strategy_name": "basket_strategy",
        "baskets": [new_basket.to_dict()],
    }

    # No DB pool → skip persistence, just update memory
    await strategy.on_discovered_baskets(event)

    assert new_basket.assets in strategy._baskets
    # Non-expired baskets are preserved; new one is added alongside
    assert len(strategy.baskets) == 2


@pytest.mark.asyncio
async def test_on_discovered_baskets_ignores_other_strategy(strategy):
    """Events for other strategies are ignored."""
    event = {
        "strategy_name": "other_strategy",
        "baskets": [],
    }
    await strategy.on_discovered_baskets(event)
    # State unchanged
    assert len(strategy.baskets) == 1


@pytest.mark.asyncio
async def test_on_baskets_invalidated_removes_basket(strategy, basket):
    """on_baskets_invalidated removes the basket from in-memory state."""
    event = {
        "strategy_name": "basket_strategy",
        "invalidated_baskets": [list(basket.assets)],
    }
    await strategy.on_baskets_invalidated(event)
    assert basket.assets not in strategy._baskets


@pytest.mark.asyncio
async def test_on_position_closed_expires_basket_on_stop_loss(strategy, basket):
    """Risk-manager STOP_LOSS_HIT soft-expires the basket."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "basket_assets": list(basket.assets),
        "triggered_by": "risk_manager",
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
        "triggered_by": "risk_manager",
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
        "triggered_by": "risk_manager",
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
        "triggered_by": "risk_manager",
        "reason": PositionCloseReason.TAKE_PROFIT_HIT,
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
async def test_on_position_closed_keeps_basket_when_metadata_missing(
    strategy, basket
):
    """A position without basket_assets metadata is ignored."""
    position = MagicMock(spec=Position)
    position.id = "pos_1"
    position.legs = []
    position.metadata = {
        "triggered_by": "risk_manager",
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
        "triggered_by": "risk_manager",
        "reason": PositionCloseReason.STOP_LOSS_HIT,
    }

    await strategy.on_position_closed(position)

    publisher_calls = [
        c for c in strategy.publisher.publish.await_args_list if c.args[0] == "trading:unlock"
    ]
    assert len(publisher_calls) == 1
    payload = json.loads(publisher_calls[0].args[1]["data"])
    assert payload["strategy"] == strategy.strategy_name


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

    publisher_calls = [
        c for c in strategy.publisher.publish.await_args_list if c.args[0] == "trading:unlock"
    ]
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
    strategy.position_manager.get_active_positions.assert_not_called()


# ============================================================================
# Tests: Pause Levels (ADR-014 D1/D2)
# ============================================================================


class TestPauseLevel:
    """Pause-level behaviour for BasketStrategy (inherited from
    BaseStrategy, ADR-014 D1).

    - set_pause_level transitions the state + derived flags
    - convenience helpers (pause_entries / pause_entries_and_exits / resume)
    - process_basket short-circuits in ENTRIES_AND_EXITS
    - process_basket skips entries in ENTRIES (exits still run)
    - start_listening resets to NONE
    """

    def test_default_pause_level_is_none(self, config):
        """A freshly-constructed BasketStrategy has pause_level=NONE
        and both derived flags False."""
        pm = AsyncMock(spec=BasePositionManager)
        s = _make_strategy(config, position_manager=pm)
        assert s.pause_level == PauseLevel.NONE
        assert s._entries_paused is False
        assert s._exits_paused is False

    def test_set_pause_level_entries_flips_entries_only(self, strategy):
        """``set_pause_level(ENTRIES)`` flips ``_entries_paused`` only."""
        s = strategy
        s.set_pause_level(PauseLevel.ENTRIES)
        assert s.pause_level == PauseLevel.ENTRIES
        assert s._entries_paused is True
        assert s._exits_paused is False

    def test_set_pause_level_entries_and_exits_flips_both(self, strategy):
        """``set_pause_level(ENTRIES_AND_EXITS)`` flips both flags."""
        s = strategy
        s.set_pause_level(PauseLevel.ENTRIES_AND_EXITS)
        assert s.pause_level == PauseLevel.ENTRIES_AND_EXITS
        assert s._entries_paused is True
        assert s._exits_paused is True

    def test_resume_resets_to_none(self, strategy):
        """After pausing, ``resume()`` resets to NONE."""
        s = strategy
        s.set_pause_level(PauseLevel.ENTRIES_AND_EXITS)
        s.resume()
        assert s.pause_level == PauseLevel.NONE
        assert s._entries_paused is False
        assert s._exits_paused is False

    def test_pause_entries_helper_sets_entries_level(self, strategy):
        """``pause_entries()`` is a convenience wrapper for
        ``set_pause_level(ENTRIES)``."""
        s = strategy
        s.pause_entries()
        assert s.pause_level == PauseLevel.ENTRIES

    def test_pause_entries_and_exits_helper_sets_both_level(self, strategy):
        """``pause_entries_and_exits()`` is a convenience wrapper for
        ``set_pause_level(ENTRIES_AND_EXITS)``."""
        s = strategy
        s.pause_entries_and_exits()
        assert s.pause_level == PauseLevel.ENTRIES_AND_EXITS

    def test_set_pause_level_rejects_non_enum(self, strategy):
        """A non-``PauseLevel`` value raises ``TypeError``."""
        s = strategy
        with pytest.raises(TypeError):
            s.set_pause_level("entries")  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_process_basket_short_circuits_in_entries_and_exits(
        self, strategy, basket
    ):
        """In ``ENTRIES_AND_EXITS`` the spread analysis + DB call +
        both decision paths are skipped (``process_basket`` returns
        at the top). The position manager's ``get_active_positions``
        must NOT be called.
        """
        s = strategy
        # Seed prices so _has_sufficient_data would return True
        prices_map = {"BTCUSDT": 40000.0, "ETHUSDT": 2500.0, "BNBUSDT": 300.0}
        for asset, price in prices_map.items():
            s.prices[asset] = price

        s.position_manager.get_active_positions = AsyncMock(return_value=[])

        s.set_pause_level(PauseLevel.ENTRIES_AND_EXITS)
        await s.process_basket(basket)

        # Short-circuit: no DB call, no signal.
        s.position_manager.get_active_positions.assert_not_called()
        s.publisher.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_basket_in_entries_skips_open_position(
        self, strategy, basket
    ):
        """In ``ENTRIES`` the strategy still queries positions (exits
        are not paused) but does NOT open a new position even when z
        exceeds the entry threshold. The mock publisher must NOT
        receive an ``OPEN`` signal."""
        s = strategy
        # Seed prices that produce an extreme z-score
        # (spread_mean=0, spread_std=0.01, so z = spread / 0.01)
        prices_map = {"BTCUSDT": 42000.0, "ETHUSDT": 2500.0, "BNBUSDT": 300.0}
        for asset, price in prices_map.items():
            s.prices[asset] = price

        s.position_manager.get_active_positions = AsyncMock(return_value=[])

        s.set_pause_level(PauseLevel.ENTRIES)
        await s.process_basket(basket)

        # DB call happened (exits path runs), but no OPEN signal.
        s.position_manager.get_active_positions.assert_called_once()
        s.publisher.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_process_basket_in_entries_still_closes_positions(
        self, strategy, basket
    ):
        """In ``ENTRIES`` the exit path still runs: if z has reverted,
        an existing position is closed. Verify a CLOSE signal is
        published."""
        s = strategy
        # Seed prices at the mean → z ≈ 0 < zscore_exit
        prices_map = {"BTCUSDT": 40000.0, "ETHUSDT": 2500.0, "BNBUSDT": 300.0}
        for asset, price in prices_map.items():
            s.prices[asset] = price

        # Set spread_mean to match current prices → z ≈ 0
        w = np.array(basket.cointegrating_vector)
        log_prices = np.log([40000.0, 2500.0, 300.0])
        state = s._baskets[basket.assets]
        state.metadata.spread_mean = float(w @ log_prices)  # type: ignore[union-attr]
        state.metadata.spread_std = 0.01  # type: ignore[union-attr]

        # Mock an existing open position for this basket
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
        s.position_manager.get_active_positions = AsyncMock(return_value=[mock_pos])

        s.set_pause_level(PauseLevel.ENTRIES)
        await s.process_basket(basket)

        # A CLOSE signal should be published (z reverted → exit)
        s.publisher.publish.assert_called_once()
        published_data = s.publisher.publish.call_args[0][1]["data"]
        signal_dict = json.loads(published_data)
        assert signal_dict["signal_type"] == "CLOSE"

    def test_start_listening_resets_pause_level(self, strategy):
        """``start_listening`` resets pause_level to NONE."""
        s = strategy
        s.set_pause_level(PauseLevel.ENTRIES_AND_EXITS)
        # start_listening needs a consumer mock; set one
        s.consumer = MagicMock()
        s.consumer.start = MagicMock()
        s.start_listening()
        assert s.pause_level == PauseLevel.NONE
        assert s._entries_paused is False
        assert s._exits_paused is False
