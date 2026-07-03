"""Declarative stream listener interfaces and shared helpers.

Provides mixin classes that declare callback interfaces for components that
consume typed stream data.  Components call ``consumer.register_callback``
directly — no wrapper layer — and use the shared :class:`StreamKey` constants
and ``parse_*`` helpers to stay consistent.

Example::

    class MyStrategy(BaseStrategy, TickListener):
        @property
        def symbols(self) -> Set[str]:
            return {"BTCUSDT", "ETHUSDT"}

        async def on_tick(self, tick: TickData) -> None:
            ...
"""

import json
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Set, cast

from src.domain import Position, Signal, TelegramNotification, TickData

# ---------------------------------------------------------------------------
# Shared parsers
# ---------------------------------------------------------------------------


def parse_tick_data(raw: dict) -> TickData:
    """Parse raw stream payload into TickData."""
    return TickData(**json.loads(raw["data"]))


def parse_position(raw: dict) -> Position:
    """Parse raw stream payload into Position."""
    return Position(**json.loads(raw["data"]))


def parse_signal(raw: dict) -> Signal:
    """Parse raw stream payload into Signal."""
    return Signal(**json.loads(raw["data"]))


def parse_telegram_notification(raw: dict) -> TelegramNotification:
    """Parse raw stream payload into a TelegramNotification."""
    return TelegramNotification(**json.loads(raw["data"]))


def parse_json_data(raw: dict) -> dict:
    """Parse raw stream payload as plain JSON dict."""
    return cast(dict, json.loads(raw["data"]))


_DATETIME_FIELDS = ("discovered_at", "expires_at")


def _parse_iso_datetime(value: Any) -> Any:
    """Rehydrate a datetime from its JSON-serialized ISO string form.

    Returns the value unchanged if it is not a string (already-parsed
    datetime) or cannot be parsed (defensive: keeps the event usable).
    """
    if not isinstance(value, str):
        return value
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return value


def parse_discovered_pairs_event(raw: dict) -> dict:
    """Parse ``pairs:updated`` payload, restoring tuple and datetime types.

    The publisher serializes the ``pair`` field of each entry as a JSON
    array (see design.md §6 Pair Update) and emits ``discovered_at`` /
    ``expires_at`` as ISO strings via ``default=str`` in
    ``src/pair_discovery/job.py:201``. JSON arrays round-trip as Python
    lists, but ``DiscoveredPair.pair`` is typed as ``tuple[str, str]`` and
    is used as a ``set``/``dict`` key downstream. The datetime fields
    must be restored so downstream callers can call ``.isoformat()`` and
    do date arithmetic without an ``AttributeError``.

    This parser converts ``pair`` lists back to tuples and
    ``discovered_at`` / ``expires_at`` strings back to ``datetime``
    objects so the strategy callback can use the payload directly.
    """
    payload = json.loads(raw["data"])
    for dp in payload.get("pairs", []):
        pair = dp.get("pair")
        if isinstance(pair, list):
            dp["pair"] = tuple(pair)
        for field in _DATETIME_FIELDS:
            if field in dp:
                dp[field] = _parse_iso_datetime(dp[field])
    return cast(dict, payload)


def parse_pairs_deleted(raw: dict) -> dict:
    """Parse ``pairs:deleted`` payload."""
    return cast(dict, json.loads(raw["data"]))


def parse_pairs_invalidate(raw: dict) -> dict:
    """Parse ``pairs:invalidate`` payload (T-037; ADR-013 D3).

    The publisher serialises ``invalidated_pairs`` as a JSON array of
    ``[sym1, sym2]`` lists. Downstream consumers (``PairsStrategy``)
    use the pair tuple as a ``dict`` key, so we rehydrate each entry
    back to a tuple (mirrors the ``parse_discovered_pairs_event``
    round-trip convention for ``pairs:updated``).

    ``invalidated_at`` is kept as an ISO string; consumers that need
    a ``datetime`` can call :func:`datetime.fromisoformat` (the
    publisher uses ``default=str`` in
    ``src/telegram_bot/handlers.py`` so the field is already a
    JSON-safe value).
    """
    payload = json.loads(raw["data"])
    pairs = payload.get("invalidated_pairs", [])
    rehydrated: list[tuple[str, str]] = []
    for entry in pairs:
        if isinstance(entry, list) and len(entry) == 2:
            rehydrated.append((entry[0], entry[1]))
    payload["invalidated_pairs"] = rehydrated
    return cast(dict, payload)


# ---------------------------------------------------------------------------
# Stream key constants
# ---------------------------------------------------------------------------


class StreamKey:
    """Centralized stream key patterns."""

    MARKET_DATA = "market_data:{symbol}"
    MARKET_DATA_ALL = "market_data:all"
    SYMBOLS_UNTRADEABLE = "symbols:untradeable"
    PAIRS_UPDATED = "pairs:updated"
    PAIRS_INVALIDATE = "pairs:invalidate"
    PAIRS_DELETED = "pairs:deleted"
    BASKETS_UPDATED = "baskets:updated"
    BASKETS_INVALIDATE = "baskets:invalidate"
    DISCOVERY_COMPLETED = "discovery:completed"
    EXECUTED_TRADES = "executed_trades"
    TRADE_ON_DEMAND = "trade_on_demand"
    POSITIONS_OPENED = "positions:opened"
    POSITIONS_CLOSED = "positions:closed"
    POSITIONS_CLOSED_STRATEGY = "positions:closed:{strategy}"
    SIGNALS = "signals:{strategy}"
    TELEGRAM_NOTIFY = "telegram:notify"
    TRADING_LOCK = "trading:lock"
    TRADING_UNLOCK = "trading:unlock"

    @classmethod
    def market_data(cls, symbol: str) -> str:
        return cls.MARKET_DATA.format(symbol=symbol)

    @classmethod
    def positions_closed(cls, strategy: str) -> str:
        return cls.POSITIONS_CLOSED_STRATEGY.format(strategy=strategy)

    @classmethod
    def signals(cls, strategy: str) -> str:
        return cls.SIGNALS.format(strategy=strategy)


# ---------------------------------------------------------------------------
# Listener mixins
# ---------------------------------------------------------------------------


class TickListener(ABC):
    """Mixin for components that consume parsed TickData.

    Subclasses must implement ``symbols``.
    The component is responsible for calling
    ``consumer.register_callback(StreamKey.market_data(symbol), ...)``
    when it wants tick data and ``consumer.unregister_callback(...)``
    when it no longer needs it.
    """

    @property
    @abstractmethod
    def symbols(self) -> Set[str]:
        """Symbols this listener wants tick data for."""
        ...

    async def on_tick(self, tick: TickData) -> None:
        """Called with a parsed TickData. Override to handle ticks."""
        pass


class PositionCloseListener(ABC):
    """Mixin for components that react to position close events."""

    @property
    @abstractmethod
    def strategy_name(self) -> str:
        """Strategy name used to build the stream key."""
        ...

    async def on_position_closed(self, position: Position) -> None:
        """Called when a position is closed."""
        pass


class PairDiscoveryListener(ABC):
    """Mixin for components that react to pair discovery updates."""

    async def on_discovered_pairs(self, event: dict) -> None:
        """Called when the pair discovery job publishes new pairs."""
        pass


class PairInvalidateListener(ABC):
    """Mixin for components that react to operator-driven pair
    invalidations (T-037; ADR-013 D3).

    The Telegram bot publishes ``pairs:invalidate`` as a pure
    publisher; the strategy owns the ``discovered_pairs`` table writes.
    Subscribers soft-delete the row (``expires_at = now()``) and mark
    the in-memory pair expired. Expired pairs with no open positions
    are physically dropped; pairs with open positions are kept for
    exit-only processing until the last position closes.

    Implementations must:
    - Persist the expiry by setting ``expires_at = now()`` in the DB.
    - Mark the in-memory pair expired (new entries blocked, existing
      positions continue to close normally).
    - Clean up expired pairs with no open positions by hard-deleting
      the DB row and removing the in-memory state.
    - Leave expired pairs with open positions in memory; the
      ``on_position_closed`` cleanup will remove them once the last
      position closes.
    """

    @property
    @abstractmethod
    def strategy_name(self) -> str:
        """Strategy name used to build the stream key."""
        ...

    async def on_pairs_invalidated(self, event: dict) -> None:
        """Called with the parsed ``pairs:invalidate`` payload.

        Payload shape (post-parse):
        - ``strategy_name``: ``str`` — the originating strategy
        - ``invalidated_pairs``: ``list[tuple[str, str]]`` — the
          pair tuples to mark OBSOLETE
        - ``invalidated_at``: ``str`` — ISO timestamp of the event
        """
        pass


class BasketDiscoveryListener(ABC):
    """Mixin for components that react to basket discovery updates
    (ADR-016 D6).

    Mirrors :class:`PairDiscoveryListener` for cointegration baskets.
    The ``BasketDiscoveryJob`` publishes ``baskets:updated``; the
    ``BasketStrategy`` consumes it and persists to ``discovered_baskets``.
    """

    async def on_discovered_baskets(self, event: dict) -> None:
        """Called when the basket discovery job publishes new baskets."""
        pass


class BasketInvalidateListener(ABC):
    """Mixin for components that react to operator-driven basket
    invalidations (ADR-016 D6; mirrors ADR-013 D3 for baskets).

    The Telegram bot publishes ``baskets:invalidate`` as a pure
    publisher; the strategy owns the ``discovered_baskets`` table writes.
    """

    @property
    @abstractmethod
    def strategy_name(self) -> str:
        """Strategy name used to build the stream key."""
        ...

    async def on_baskets_invalidated(self, event: dict) -> None:
        """Called with the parsed ``baskets:invalidate`` payload."""
        pass


class ExecutedTradesListener(ABC):
    """Mixin for components that react to executed trade events."""

    async def on_position_opened(self, position: Position) -> None:
        """Called when a position is opened from the positions:opened stream."""
        pass

    async def on_position_closed(self, position: Position) -> None:
        """Called when a position is closed from the positions:closed stream."""
        pass


class DiscoveryCompletedListener(ABC):
    """Mixin for components that react to discovery completion events."""

    async def on_discovery_completed(self, event: dict) -> None:
        """Called when the pair discovery job completes a run."""
        pass


class SymbolUntradeableListener(ABC):
    """Mixin for components that react to symbols becoming untradeable."""

    async def on_symbols_untradeable(self, symbols: Set[str]) -> None:
        """Called with a set of symbols that failed to open a position."""
        pass


class PairDeletionListener(ABC):
    """Mixin for components that react to pair deletion events."""

    async def on_pairs_deleted(self, event: dict) -> None:
        """Called when pairs are deleted from tracking."""
        pass


class TradeSignalListener(ABC):
    """Mixin for components that react to trade-on-demand signals."""

    async def on_trade_signal(self, signal: Signal) -> None:
        """Called with a parsed Signal from the trade_on_demand stream."""
        pass


class TelegramNotificationListener(ABC):
    """Mixin for components that consume parsed TelegramNotification.

    The single in-tree consumer is the Telegram bot
    (src/telegram_bot/bot.py::TelegramBot.on_telegram_notification).
    See ADR-007 for the binding design: outbound operator alerts
    travel on the ``telegram:notify`` Redis Stream and the bot is
    the sole consumer.
    """

    async def on_telegram_notification(
        self, notification: TelegramNotification
    ) -> None:
        """Override to handle inbound notifications."""
        pass
