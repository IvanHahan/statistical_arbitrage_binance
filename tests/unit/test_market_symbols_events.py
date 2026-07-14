"""Unit tests for MARKET_SYMBOLS_UPDATED event helpers and publishers."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.event_bus import EventType
from src.services.event_bus.market_symbols import (
    market_symbols_payload,
    parse_market_symbols_payload,
    publish_market_symbols_updated,
)


def test_market_symbols_payload_round_trip() -> None:
    payload = market_symbols_payload(
        strategy_name="basket_strategy_3",
        symbols=["ETHUSDT", "BTCUSDT"],
    )

    strategy_name, symbols = parse_market_symbols_payload(payload)

    assert strategy_name == "basket_strategy_3"
    assert symbols == {"BTCUSDT", "ETHUSDT"}


@pytest.mark.asyncio
async def test_publish_market_symbols_updated() -> None:
    event_bus = MagicMock()
    event_bus.publish = AsyncMock()

    await publish_market_symbols_updated(
        event_bus,
        strategy_name="position_monitor",
        symbols={"BTCUSDT"},
    )

    event_bus.publish.assert_awaited_once_with(
        EventType.MARKET_SYMBOLS_UPDATED,
        market_symbols_payload(
            strategy_name="position_monitor", symbols={"BTCUSDT"}
        ),
    )
