"""``Runner._register_all_callbacks`` wires the basket listeners (ADR-017 D6).

This is the **binding test for the prerequisite bug fix**: in T-040 the
runner never registered ``BASKETS_UPDATED`` / ``BASKETS_INVALIDATE`` callbacks
for ``BasketDiscoveryListener`` / ``BasketInvalidateListener``. The pair
equivalents (``PAIRS_UPDATED`` / ``PAIRS_INVALIDATE``) were wired; the basket
equivalents were not — so a ``BasketStrategy`` only ever saw DB-loaded
baskets at startup, never fresh ``BasketDiscoveryJob`` results. ADR-017 D6
fills that gap. This test fails if the wiring is removed.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from src.position_manager import BasePositionManager
from src.strategies.basket_strategy import BasketStrategy, BasketStrategyConfig
from src.streams.listeners import StreamKey


def _make_basket_strategy() -> BasketStrategy:
    pm = AsyncMock(spec=BasePositionManager)
    consumer = MagicMock()
    strat = BasketStrategy(
        config=BasketStrategyConfig(),
        position_manager=pm,
        consumer=consumer,
    )
    strat.strategy_name = "basket_strategy_3"
    return strat


def _build_runner():
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())
    # _register_all_callbacks touches trade_manager.consumer + risk_manager.consumer.
    runner.trade_manager = MagicMock()
    runner.risk_manager = MagicMock()
    return runner


def test_register_callbacks_wires_baskets_updated():
    """``BASKETS_UPDATED`` is registered for every BasketStrategy so
    discovery updates reach the strategy."""
    runner = _build_runner()
    strat = _make_basket_strategy()
    runner.strategies = {"basket_strategy_3": strat}

    runner._register_all_callbacks()

    registered_streams = [
        c.args[0] for c in strat.consumer.register_callback.call_args_list
    ]
    assert StreamKey.BASKETS_UPDATED in registered_streams


def test_register_callbacks_wires_baskets_invalidate():
    """``BASKETS_INVALIDATE`` is registered for every BasketStrategy
    (the operator-driven invalidation path)."""
    runner = _build_runner()
    strat = _make_basket_strategy()
    runner.strategies = {"basket_strategy_3": strat}

    runner._register_all_callbacks()

    registered_streams = [
        c.args[0] for c in strat.consumer.register_callback.call_args_list
    ]
    assert StreamKey.BASKETS_INVALIDATE in registered_streams


def test_register_callbacks_wires_basket_listeners_for_multiple_instances():
    """Each of several basket instances gets its own listener registration."""
    runner = _build_runner()
    strats = {}
    for name in ("basket_strategy_3", "basket_strategy_5", "basket_strategy_10"):
        s = _make_basket_strategy()
        s.strategy_name = name
        strats[name] = s
    runner.strategies = strats

    runner._register_all_callbacks()

    for name, strat in strats.items():
        streams = [c.args[0] for c in strat.consumer.register_callback.call_args_list]
        assert StreamKey.BASKETS_UPDATED in streams, f"{name} missing BASKETS_UPDATED"
        assert (
            StreamKey.BASKETS_INVALIDATE in streams
        ), f"{name} missing BASKETS_INVALIDATE"


def test_register_callbacks_uses_the_strategy_callback_handlers():
    """The registered callback for BASKETS_UPDATED is the strategy's
    ``on_discovered_baskets`` (not some other handler)."""
    runner = _build_runner()
    strat = _make_basket_strategy()
    runner.strategies = {"basket_strategy_3": strat}

    runner._register_all_callbacks()

    for call in strat.consumer.register_callback.call_args_list:
        if call.args[0] == StreamKey.BASKETS_UPDATED:
            assert call.args[1] == strat.on_discovered_baskets
        if call.args[0] == StreamKey.BASKETS_INVALIDATE:
            assert call.args[1] == strat.on_baskets_invalidated
