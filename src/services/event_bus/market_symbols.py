"""Helpers for :data:`~src.services.event_bus.in_memory.EventType.MARKET_SYMBOLS_UPDATED`."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.services.event_bus.in_memory import EventType
from src.services.event_bus.payloads import parse_json_data

if TYPE_CHECKING:
    from src.services.event_bus.service import RedisEventBusService


@dataclass(frozen=True, slots=True)
class MarketSymbolsUpdatedEvent:
    """Symbol demand published by a strategy or tick consumer.

    Wrapped on the event bus as ``{"data": "<json>"}`` where the JSON body
    contains ``source`` and ``symbols``.
    """

    source: str
    symbols: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def create(
        cls,
        *,
        source: str,
        symbols: set[str] | list[str] | frozenset[str],
    ) -> MarketSymbolsUpdatedEvent:
        return cls(source=source, symbols=frozenset(symbols))

    @classmethod
    def from_payload(cls, payload: dict) -> MarketSymbolsUpdatedEvent:
        """Parse a bus envelope or bare JSON dict."""
        event = parse_json_data(payload) if "data" in payload else payload
        source = str(event.get("source", ""))
        raw_symbols = event.get("symbols", []) or []
        return cls(
            source=source,
            symbols=frozenset(str(symbol) for symbol in raw_symbols),
        )

    def to_payload(self) -> dict:
        """Build the standard ``{"data": ...}`` bus envelope."""
        return {
            "data": json.dumps(
                {
                    "source": self.source,
                    "symbols": sorted(self.symbols),
                }
            )
        }


def market_symbols_payload(*, source: str, symbols: set[str] | list[str]) -> dict:
    """Build the standard envelope for a market-symbol demand update."""
    return MarketSymbolsUpdatedEvent.create(source=source, symbols=symbols).to_payload()


def parse_market_symbols_payload(payload: dict) -> MarketSymbolsUpdatedEvent:
    """Parse a :data:`EventType.MARKET_SYMBOLS_UPDATED` payload."""
    return MarketSymbolsUpdatedEvent.from_payload(payload)


async def publish_market_symbols_updated(
    event_bus: RedisEventBusService,
    *,
    source: str,
    symbols: set[str] | list[str],
) -> None:
    """Announce the tick symbols a strategy (or service) requires."""
    await event_bus.publish(
        EventType.MARKET_SYMBOLS_UPDATED,
        MarketSymbolsUpdatedEvent.create(source=source, symbols=symbols).to_payload(),
    )


__all__ = [
    "MarketSymbolsUpdatedEvent",
    "market_symbols_payload",
    "parse_market_symbols_payload",
    "publish_market_symbols_updated",
]
