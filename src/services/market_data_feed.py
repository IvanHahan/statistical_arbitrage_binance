"""Market data feed protocol (ADR-019 Phase 1)."""

from __future__ import annotations

from typing import Awaitable, Callable, List, Protocol, Union, runtime_checkable

from src.domain import TickData

TickCallback = Callable[[str, TickData], Union[Awaitable[None], None]]


@runtime_checkable
class MarketDataFeed(Protocol):
    """Streams normalized ticks for demanded symbols."""

    async def watch_ticker(
        self,
        symbols: Union[str, List[str]],
        callback: TickCallback | None = None,
    ) -> None: ...

    async def close(self) -> None: ...


__all__ = ["MarketDataFeed", "TickCallback"]
