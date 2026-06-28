"""Per-instance ``strategy_name`` isolation for ``BasketStrategy`` (ADR-017 D2).

The pipeline isolates by ``strategy_name`` end to end. This file pins two
seams directly:

- **Signals** — each instance publishes on its own ``signals:{strategy_name}``
  stream (so ``TradeManager`` routes to the right instance's positions).
- **Discovery events** — ``on_discovered_baskets`` / ``on_baskets_invalidated``
  early-return when the event's ``strategy_name`` does not match the
  instance's own (the shared ``baskets:updated`` stream carries every
  instance's publish; non-matching instances must ignore it).
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from src.basket_discovery.models import DiscoveredBasket
from src.position_manager import BasePositionManager
from src.strategies.basket_strategy import BasketStrategy, BasketStrategyConfig
from src.strategies.price_tracker import PriceTrackerConfig


def _config() -> BasketStrategyConfig:
    return BasketStrategyConfig(
        zscore_entry=2.0,
        zscore_exit=0.5,
        basket_capital_usd=1000.0,
        max_positions=1,
        commission_rate=0.0005,
        min_profit_margin_pct=0.003,
        price_tracker=PriceTrackerConfig(
            lookback_period=10,
            tick_accumulation_sec=0.5,
            slow_ema_period=1,
            fast_ema_period=1,
        ),
    )


def _make_strategy(name: str) -> BasketStrategy:
    pm = AsyncMock(spec=BasePositionManager)
    pm.get_active_positions.return_value = []
    publisher = AsyncMock()
    strat = BasketStrategy(config=_config(), position_manager=pm, publisher=publisher)
    # ADR-017 D2: the runner sets the instance attr from the dict key.
    strat.strategy_name = name
    return strat


@pytest_asyncio.fixture
async def strategy_3() -> BasketStrategy:
    return _make_strategy("basket_strategy_3")


@pytest_asyncio.fixture
async def strategy_5() -> BasketStrategy:
    return _make_strategy("basket_strategy_5")


# ---------------------------------------------------------------------------
# strategy_name is the per-instance identity
# ---------------------------------------------------------------------------


def test_strategy_name_is_overridable_per_instance(strategy_3, strategy_5):
    """The class attr is a default; the instance attr (set by the runner)
    is the per-instance identity."""
    assert strategy_3.strategy_name == "basket_strategy_3"
    assert strategy_5.strategy_name == "basket_strategy_5"
    assert strategy_3.strategy_name != strategy_5.strategy_name


# ---------------------------------------------------------------------------
# Discovery events: name filtering on the shared baskets:updated stream
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_discovered_baskets_ignores_other_strategy_name(strategy_3):
    """A ``baskets:updated`` event for a different strategy_name is a no-op:
    no in-memory update, no DB write (the event is on the shared stream)."""
    event = {
        "strategy_name": "basket_strategy_5",
        "baskets": [
            DiscoveredBasket(
                assets=("BTCUSDT", "ETHUSDT", "BNBUSDT"),
                cointegrating_vector=(1.0, -0.5, -0.5),
                spread_mean=0.0,
                spread_std=0.01,
                half_life_hours=5.0,
                trace_pvalue=0.03,
                correlation=0.85,
                discovered_at=__import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc
                ),
                expires_at=__import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc
                ),
                lookback_days=30,
            ).to_dict()
        ],
    }
    await strategy_3.on_discovered_baskets(event)
    assert strategy_3._baskets == {}  # no update for a mismatched name


@pytest.mark.asyncio
async def test_on_discovered_baskets_acts_on_matching_name(strategy_3):
    """A ``baskets:updated`` event whose strategy_name matches IS applied."""
    event = {
        "strategy_name": "basket_strategy_3",
        "baskets": [
            DiscoveredBasket(
                assets=("BTCUSDT", "ETHUSDT", "BNBUSDT"),
                cointegrating_vector=(1.0, -0.5, -0.5),
                spread_mean=0.0,
                spread_std=0.01,
                half_life_hours=5.0,
                trace_pvalue=0.03,
                correlation=0.85,
                discovered_at=__import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc
                ),
                expires_at=__import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc
                ),
                lookback_days=30,
            ).to_dict()
        ],
    }
    await strategy_3.on_discovered_baskets(event)
    assert ("BTCUSDT", "ETHUSDT", "BNBUSDT") in strategy_3._baskets


@pytest.mark.asyncio
async def test_on_baskets_invalidated_ignores_other_strategy_name(strategy_3):
    """A ``baskets:invalidate`` event for a different name is a no-op."""
    # Seed a basket so we can assert it is NOT removed by a mismatched event.
    from datetime import datetime, timedelta, timezone

    basket = DiscoveredBasket(
        assets=("BTCUSDT", "ETHUSDT", "BNBUSDT"),
        cointegrating_vector=(1.0, -0.5, -0.5),
        spread_mean=0.0,
        spread_std=0.01,
        half_life_hours=5.0,
        trace_pvalue=0.03,
        correlation=0.85,
        discovered_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=48),
        lookback_days=30,
    )
    strategy_3._baskets[basket.assets] = basket

    await strategy_3.on_baskets_invalidated(
        {
            "strategy_name": "basket_strategy_5",
            "invalidated_baskets": [["BTCUSDT", "ETHUSDT", "BNBUSDT"]],
        }
    )
    assert basket.assets in strategy_3._baskets  # untouched


# ---------------------------------------------------------------------------
# Signal stream: each instance publishes on its own signals:<name> stream
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_signals_publish_to_per_instance_stream(strategy_3, strategy_5):
    """When two instances open the same basket, each publishes on its own
    ``signals:<strategy_name>`` stream — the isolation TradeManager relies on."""
    from datetime import datetime, timedelta, timezone

    basket = DiscoveredBasket(
        assets=("BTCUSDT", "ETHUSDT", "BNBUSDT"),
        cointegrating_vector=(1.0, -0.5, -0.5),
        spread_mean=0.0,
        spread_std=0.01,
        half_life_hours=5.0,
        trace_pvalue=0.03,
        correlation=0.85,
        discovered_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=48),
        lookback_days=30,
    )

    import numpy as np

    for strat in (strategy_3, strategy_5):
        strat._baskets[basket.assets] = basket
        # Drive an open via the internal path with a contrived extreme z.
        await strat._open_position(
            z=3.0, basket=basket, prices=np.array([100.0, 50.0, 20.0])
        )

    streams_published = {
        name: [c.args[0] for c in strat.publisher.publish.call_args_list]
        for name, strat in (
            ("basket_strategy_3", strategy_3),
            ("basket_strategy_5", strategy_5),
        )
    }
    assert "signals:basket_strategy_3" in streams_published["basket_strategy_3"]
    assert "signals:basket_strategy_5" in streams_published["basket_strategy_5"]
    # No cross-contamination.
    assert "signals:basket_strategy_5" not in streams_published["basket_strategy_3"]
    assert "signals:basket_strategy_3" not in streams_published["basket_strategy_5"]
