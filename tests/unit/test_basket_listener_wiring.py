"""``Runner._register_all_callbacks`` wires the basket listeners (ADR-017 D6).

This is the **binding test for the prerequisite bug fix**: in T-040 the
runner never registered ``BASKETS_UPDATED`` / ``BASKETS_INVALIDATE`` callbacks
for ``BasketDiscoveryListener`` / ``BasketInvalidateListener``. So a
``BasketStrategy`` only ever saw DB-loaded baskets at startup, never
fresh ``BasketDiscoveryJob`` results. ADR-017 D6 fills that gap. This
test fails if the wiring is removed.
"""

from __future__ import annotations

from tests.unit.conftest import published_trade_signals, published_trading_unlocks
from unittest.mock import AsyncMock, MagicMock, patch

from src.position_manager import BasePositionManager
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.streams.listeners import StreamKey


def _make_basket_service(strategy_name: str = "basket_strategy_3") -> BasketStrategyService:
    return BasketStrategyService(
        strategy_name,
        BasketStrategyConfig(),
        position_manager=AsyncMock(spec=BasePositionManager),
        consumer=MagicMock(),
        publisher=MagicMock(),
        db_pool=MagicMock(),
        exchange_client=MagicMock(),
        process_pool=MagicMock(),
        scheduler=MagicMock(),
        discovery_config=MagicMock(basket_size=3),
    )


def _build_runner():
    with patch("src.runner.Runner.__init__", lambda self, config: None):
        from src.runner import Runner

        runner = Runner(MagicMock())
    runner.trading_service = MagicMock()
    runner.risk_manager = MagicMock()
    runner.basket_strategy_services = {}
    return runner


def test_register_callbacks_wires_baskets_updated():
    """``BASKETS_UPDATED`` is registered for every basket service."""
    runner = _build_runner()
    service = _make_basket_service()
    runner.basket_strategy_services = {"basket_strategy_3": service}

    runner._register_all_callbacks()

    calls = service.consumer.register_callback.call_args_list
    stream_keys = {c.args[0] for c in calls}
    assert StreamKey.BASKETS_UPDATED in stream_keys


def test_register_callbacks_wires_baskets_invalidate():
    """``BASKETS_INVALIDATE`` is registered for every basket service."""
    runner = _build_runner()
    service = _make_basket_service()
    runner.basket_strategy_services = {"basket_strategy_3": service}

    runner._register_all_callbacks()

    calls = service.consumer.register_callback.call_args_list
    stream_keys = {c.args[0] for c in calls}
    assert StreamKey.BASKETS_INVALIDATE in stream_keys


def test_register_callbacks_wires_basket_listeners_for_multiple_instances():
    """Each basket service instance gets its own callback wiring."""
    runner = _build_runner()
    runner.basket_strategy_services = {
        name: _make_basket_service(name)
        for name in ("basket_strategy_3", "basket_strategy_5", "basket_strategy_10")
    }

    runner._register_all_callbacks()

    for name, service in runner.basket_strategy_services.items():
        calls = service.consumer.register_callback.call_args_list
        stream_keys = {c.args[0] for c in calls}
        assert StreamKey.BASKETS_UPDATED in stream_keys, name
        assert StreamKey.BASKETS_INVALIDATE in stream_keys, name


def test_register_callbacks_uses_the_strategy_callback_handlers():
    """Callbacks must point at the strategy's own handlers."""
    runner = _build_runner()
    service = _make_basket_service()
    runner.basket_strategy_services = {"basket_strategy_3": service}

    runner._register_all_callbacks()

    handlers = {
        c.args[1] for c in service.consumer.register_callback.call_args_list
    }
    assert service.on_discovered_baskets in handlers
    assert service.on_baskets_invalidated in handlers
