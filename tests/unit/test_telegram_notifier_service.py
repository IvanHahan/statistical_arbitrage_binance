"""Unit tests for :class:`TelegramNotifierService`."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.domain import Position, PositionLeg, TelegramNotification
from src.services.event_bus import EventBus, EventType, reset_bus
from src.services.event_bus.service import RedisEventBusService
from src.services.service import ServiceState
from src.services.telegram_bot_service import TelegramBotService
from src.services.telegram_notifier_service import TelegramNotifierService
from src.utils.config import TelegramConfig


def _build_telegram_bot(monkeypatch: pytest.MonkeyPatch) -> TelegramBotService:
    cfg = TelegramConfig(
        api_id="1",
        api_hash="a" * 32,
        bot_token="0:0",
        chat_id="1",
    )
    fake_client_cls = MagicMock()
    fake_client = MagicMock()
    fake_client.is_connected = False
    fake_client_cls.return_value = fake_client
    monkeypatch.setattr("src.services.telegram_bot_service.Client", fake_client_cls)
    return TelegramBotService(cfg)


def _build_event_bus_service() -> RedisEventBusService:
    wrapper = MagicMock()
    wrapper.connect = AsyncMock(return_value=True)
    wrapper.is_connected = True
    wrapper.disconnect = AsyncMock()
    from src.services.redis_service import RedisService

    return RedisEventBusService(RedisService(wrapper))


@pytest.fixture(autouse=True)
def _reset_bus_singleton() -> None:
    reset_bus()
    yield
    reset_bus()


@pytest.mark.asyncio
async def test_on_start_registers_both_event_listeners(monkeypatch) -> None:
    bot = _build_telegram_bot(monkeypatch)
    bus_service = _build_event_bus_service()
    notifier = TelegramNotifierService(bot, bus_service)

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=EventBus(),
    ):
        await bus_service.start()

    await notifier.on_start()

    listeners = bus_service.get_listeners()
    event_types = {listener.event_type for listener in listeners}
    assert EventType.EXECUTED_TRADE in event_types
    assert EventType.TELEGRAM_NOTIFICATION in event_types
    assert notifier.state == ServiceState.RUNNING


@pytest.mark.asyncio
async def test_executed_trade_forwards_to_telegram_bot(monkeypatch) -> None:
    bot = _build_telegram_bot(monkeypatch)
    bot.send_position_update = AsyncMock()  # type: ignore[method-assign]
    bus_service = _build_event_bus_service()
    notifier = TelegramNotifierService(bot, bus_service)

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=EventBus(),
    ):
        await bus_service.start()

    await notifier.on_start()

    position = Position(
        id="pos-1",
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id="leg-1",
                symbol="BTCUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=50000.0,
                expected_entry_price=50000.0,
            )
        ],
    )
    await notifier._on_executed_trade({"data": position.model_dump_json()})

    bot.send_position_update.assert_awaited_once_with(position)


@pytest.mark.asyncio
async def test_telegram_notification_forwards_to_telegram_bot(monkeypatch) -> None:
    bot = _build_telegram_bot(monkeypatch)
    bot.send_notification = AsyncMock()  # type: ignore[method-assign]
    bus_service = _build_event_bus_service()
    notifier = TelegramNotifierService(bot, bus_service)

    notification = TelegramNotification(text="alert!", level="error")
    raw = {"data": notification.model_dump_json()}
    await notifier._on_telegram_notification(raw)

    bot.send_notification.assert_awaited_once_with(notification)


@pytest.mark.asyncio
async def test_on_stop_removes_listeners(monkeypatch) -> None:
    bot = _build_telegram_bot(monkeypatch)
    bus_service = _build_event_bus_service()
    notifier = TelegramNotifierService(bot, bus_service)

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=EventBus(),
    ):
        await bus_service.start()

    await notifier.on_start()
    assert len(bus_service.get_listeners()) == 2

    await notifier.on_stop()
    assert bus_service.get_listeners() == []


@pytest.mark.asyncio
async def test_end_to_end_bus_emit_reaches_telegram_bot(monkeypatch) -> None:
    bot = _build_telegram_bot(monkeypatch)
    bot.send_notification = AsyncMock()  # type: ignore[method-assign]
    bus_service = _build_event_bus_service()
    notifier = TelegramNotifierService(bot, bus_service)

    with patch(
        "src.services.event_bus.service.RedisEventBus",
        return_value=EventBus(),
    ):
        await bus_service.start()

    await notifier.on_start()

    notification = TelegramNotification(text="hello", level="info")
    await bus_service.publish(
        EventType.TELEGRAM_NOTIFICATION,
        {"data": notification.model_dump_json()},
    )
    await asyncio.sleep(0)  # let create_task handlers run

    bot.send_notification.assert_awaited_once_with(notification)
