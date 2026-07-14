"""Helpers for :data:`~src.services.event_bus.in_memory.EventType.MARKET_SYMBOLS_UPDATED`."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from src.services.event_bus.in_memory import EventType
from src.streams.listeners import parse_json_data

if TYPE_CHECKING:
    from src.services.event_bus.service import RedisEventBusService


def market_symbols_payload(
    *, strategy_name: str, symbols: set[str] | list[str]
) -> dict:
    """Build the standard envelope for a market-symbol demand update."""
    return {
        "data": json.dumps(
            {
                "strategy_name": strategy_name,
                "symbols": sorted(set(symbols)),
            }
        )
    }


def parse_market_symbols_payload(payload: dict) -> tuple[str, set[str]]:
    """Parse a :data:`EventType.MARKET_SYMBOLS_UPDATED` payload."""
    event = parse_json_data(payload) if "data" in payload else payload
    strategy_name = str(event.get("strategy_name", ""))
    raw_symbols = event.get("symbols", []) or []
    return strategy_name, {str(symbol) for symbol in raw_symbols}


async def publish_market_symbols_updated(
    event_bus: RedisEventBusService,
    *,
    strategy_name: str,
    symbols: set[str] | list[str],
) -> None:
    """Announce the tick symbols a strategy (or service) requires."""
    await event_bus.publish(
        EventType.MARKET_SYMBOLS_UPDATED,
        market_symbols_payload(strategy_name=strategy_name, symbols=symbols),
    )


__all__ = [
    "market_symbols_payload",
    "parse_market_symbols_payload",
    "publish_market_symbols_updated",
]
