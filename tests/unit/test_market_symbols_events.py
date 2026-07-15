"""Unit tests for MARKET_SYMBOLS_UPDATED event helpers and publishers."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventType
from src.services.event_bus.market_symbols import (
    MarketSymbolsUpdatedEvent,
    market_symbols_payload,
    parse_market_symbols_payload,
    publish_market_symbols_updated,
)


def test_market_symbols_updated_event_round_trip() -> None:
    event = MarketSymbolsUpdatedEvent.create(
        source="basket_strategy_3",
        symbols=["ETHUSDT", "BTCUSDT"],
    )

    restored = MarketSymbolsUpdatedEvent.from_payload(event.to_payload())

    assert restored == event
    assert restored.symbols == frozenset({"BTCUSDT", "ETHUSDT"})


def test_market_symbols_payload_helpers() -> None:
    payload = market_symbols_payload(
        source="basket_strategy_3",
        symbols=["ETHUSDT", "BTCUSDT"],
    )

    event = parse_market_symbols_payload(payload)

    assert event.source == "basket_strategy_3"
    assert event.symbols == frozenset({"BTCUSDT", "ETHUSDT"})


@pytest.mark.asyncio
async def test_publish_market_symbols_updated() -> None:
    event_bus = MagicMock()
    event_bus.publish = AsyncMock()

    await publish_market_symbols_updated(
        event_bus,
        source="position_monitor",
        symbols={"BTCUSDT"},
    )

    event_bus.publish.assert_awaited_once_with(
        EventType.MARKET_SYMBOLS_UPDATED,
        MarketSymbolsUpdatedEvent.create(
            source="position_monitor",
            symbols={"BTCUSDT"},
        ).to_payload(),
    )
