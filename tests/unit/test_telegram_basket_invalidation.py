"""Unit tests for Telegram basket invalidation (Status → Baskets submenu)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.basket_discovery.models import DiscoveredBasket
from src.services.basket_strategy_service import (
    BasketStrategyConfig,
    BasketStrategyService,
)
from src.services.event_bus import EventType
from tests.unit.trading_service_helpers import make_mock_event_bus_service
from src.services.registry import (
    ServiceRegistry,
    get_service_registry,
    init_service_registry,
)
from src.strategies.registry import (
    StrategyRegistry,
    init_strategy_registry,
    reset_strategy_registry,
)
from src.services.service import ServiceSnapshot
from src.telegram_bot.handlers import (
    _collect_active_baskets_by_strategy,
    _format_baskets_status_text,
    _handle_baskets_status_refresh_callback,
    _handle_invalidate_all_baskets_callback,
    _handle_invalidate_all_baskets_cancel_callback,
    _handle_invalidate_all_baskets_confirm_callback,
    handle_callback,
    handle_status_baskets_button,
)
from src.telegram_bot.keyboards import (
    BTN_STATUS_BASKETS,
    get_baskets_status_keyboard,
    get_invalidate_all_baskets_confirm_keyboard,
    get_status_keyboard,
)


def _button_texts(markup):
    return [btn.text for row in markup.inline_keyboard for btn in row]


def _callback_data(markup):
    return [btn.callback_data for row in markup.inline_keyboard for btn in row]


def _reply_texts(markup):
    return [btn.text for row in markup.keyboard for btn in row]


def _discovered_basket(assets: tuple[str, ...]) -> DiscoveredBasket:
    now = datetime.now(timezone.utc)
    return DiscoveredBasket(
        assets=assets,
        cointegrating_vector=(1.0, -0.5, -0.5),
        spread_mean=0.0,
        spread_std=0.01,
        half_life_hours=5.0,
        trace_pvalue=0.03,
        correlation=0.85,
        discovered_at=now,
        expires_at=now + timedelta(hours=8),
        lookback_days=30,
    )


def _basket_strategy(name: str, assets_groups: list[tuple[str, ...]]) -> BasketStrategyService:
    position_crud = AsyncMock()
    position_crud.get_active_positions = AsyncMock(return_value=[])
    strategy = BasketStrategyService(
        name,
        BasketStrategyConfig(),
        position_crud=position_crud,
        event_bus_service=make_mock_event_bus_service(),
        db_pool=MagicMock(),
    )
    for assets in assets_groups:
        basket = _discovered_basket(assets)
        strategy.add_basket(
            assets, discovered=basket, expires_at=basket.expires_at
        )
    return strategy


def _runner_with_baskets() -> MagicMock:
    """Build a runner mock; strategies are registered on both registries."""
    basket_3 = _basket_strategy(
        "basket_strategy_3",
        [("BTCUSDT", "ETHUSDT", "BNBUSDT")],
    )
    basket_5 = _basket_strategy(
        "basket_strategy_5",
        [("SOLUSDT", "ADAUSDT", "DOTUSDT", "LINKUSDT", "AVAXUSDT")],
    )
    runner = MagicMock()
    runner.strategies = {
        "basket_strategy_3": basket_3,
        "basket_strategy_5": basket_5,
        "trend_strategy": MagicMock(),
    }
    runner.service_registry = ServiceRegistry()
    runner.service_registry.register(basket_3)
    runner.service_registry.register(basket_5)
    strategy_registry = StrategyRegistry()
    strategy_registry.register(basket_3)
    strategy_registry.register(basket_5)
    # MagicMock (not AsyncMock): registry.get_status() calls snapshot()
    # synchronously and AsyncMock would return a coroutine.
    event_bus = MagicMock()
    event_bus.service_id = "event_bus"
    event_bus.publish = AsyncMock()
    event_bus.snapshot.return_value = ServiceSnapshot(
        service_id="event_bus",
        name="Event Bus",
        state="RUNNING",
        last_error=None,
        started_at=None,
        manually_started=False,
    )
    runner.service_registry.register(event_bus)
    init_service_registry(runner.service_registry)
    init_strategy_registry(strategy_registry)
    return runner


# ---------------------------------------------------------------------------
# Keyboard builders
# ---------------------------------------------------------------------------


def test_status_keyboard_includes_baskets_button():
    texts = _reply_texts(get_status_keyboard())
    assert BTN_STATUS_BASKETS in texts


def test_baskets_status_keyboard_with_active_baskets():
    markup = get_baskets_status_keyboard(has_active_baskets=True)
    texts = _button_texts(markup)
    data = _callback_data(markup)

    assert "🚫 Invalidate All Baskets" in texts
    assert "invalidate_all_baskets" in data
    assert "baskets_status_refresh" in data
    assert "stat_status_back" in data
    assert "🔙 Back to strategies" in texts


def test_baskets_status_keyboard_without_active_baskets():
    markup = get_baskets_status_keyboard(has_active_baskets=False)
    texts = _button_texts(markup)
    data = _callback_data(markup)

    assert "🚫 Invalidate All Baskets" not in texts
    assert "invalidate_all_baskets" not in data
    assert "baskets_status_refresh" in data
    assert "stat_status_back" in data


def test_invalidate_all_baskets_confirm_keyboard():
    data = _callback_data(get_invalidate_all_baskets_confirm_keyboard())
    assert "invalidate_all_baskets_confirm" in data
    assert "invalidate_all_baskets_cancel" in data


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_collect_active_baskets_by_strategy_groups_per_name():
    _runner_with_baskets()
    grouped = _collect_active_baskets_by_strategy()

    assert set(grouped.keys()) == {"basket_strategy_3", "basket_strategy_5"}
    assert grouped["basket_strategy_3"] == [("BTCUSDT", "ETHUSDT", "BNBUSDT")]
    assert len(grouped["basket_strategy_5"]) == 1


def test_format_baskets_status_text_lists_all_strategies():
    _runner_with_baskets()
    text = _format_baskets_status_text()

    assert "basket_strategy_3" in text
    assert "BTCUSDT/ETHUSDT/BNBUSDT" in text
    assert "basket_strategy_5" in text
    assert "Total: 2 active basket(s)" in text


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handle_status_baskets_button_renders_active_baskets():
    message = AsyncMock()
    _runner_with_baskets()

    await handle_status_baskets_button(MagicMock(), message)

    message.reply_text.assert_awaited_once()
    text = message.reply_text.await_args.args[0]
    assert "Active Baskets" in text
    assert "BTCUSDT/ETHUSDT/BNBUSDT" in text


@pytest.mark.asyncio
async def test_invalidate_all_baskets_first_tap_shows_confirm():
    callback_query = AsyncMock()
    callback_query.data = "invalidate_all_baskets"
    _runner_with_baskets()

    await _handle_invalidate_all_baskets_callback(callback_query)

    callback_query.answer.assert_awaited_once()
    callback_query.edit_message_text.assert_awaited_once()
    prompt = callback_query.edit_message_text.await_args.args[0]
    assert "Invalidate all active baskets" in prompt
    assert "2 basket(s)" in prompt


@pytest.mark.asyncio
async def test_invalidate_all_baskets_confirm_publishes_per_strategy():
    callback_query = AsyncMock()
    _runner_with_baskets()

    await _handle_invalidate_all_baskets_confirm_callback(callback_query)

    event_bus = get_service_registry().get("event_bus")
    assert event_bus.publish.await_count == 2
    event_types = [
        call.args[0] for call in event_bus.publish.await_args_list
    ]
    assert event_types == [
        EventType.BASKETS_INVALIDATE,
        EventType.BASKETS_INVALIDATE,
    ]

    publish_calls = event_bus.publish.await_args_list
    payloads = [call.args[1]["data"] for call in publish_calls]
    assert '"strategy_name": "basket_strategy_3"' in payloads[0]
    assert '"strategy_name": "basket_strategy_5"' in payloads[1]
    assert '"BTCUSDT"' in payloads[0]
    assert '"SOLUSDT"' in payloads[1]


@pytest.mark.asyncio
async def test_invalidate_all_baskets_cancel_restores_status_view():
    callback_query = AsyncMock()
    _runner_with_baskets()

    await _handle_invalidate_all_baskets_cancel_callback(callback_query)

    callback_query.answer.assert_awaited_once_with("Cancelled.")
    callback_query.edit_message_text.assert_awaited_once()
    text = callback_query.edit_message_text.await_args.args[0]
    assert "Active Baskets" in text


@pytest.mark.asyncio
async def test_baskets_status_refresh_updates_view():
    callback_query = AsyncMock()
    _runner_with_baskets()

    await _handle_baskets_status_refresh_callback(callback_query)

    callback_query.answer.assert_awaited_once_with("Refreshed.")
    callback_query.edit_message_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_handle_callback_routes_invalidate_all_baskets():
    callback_query = AsyncMock()
    callback_query.data = "invalidate_all_baskets"
    _runner_with_baskets()

    await handle_callback(MagicMock(), callback_query)

    callback_query.edit_message_text.assert_awaited_once()
