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
from typing import Set, cast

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


# ---------------------------------------------------------------------------
# Stream key constants
# ---------------------------------------------------------------------------


class StreamKey:
    """Centralized stream key patterns."""

    MARKET_DATA = "market_data:{symbol}"
    MARKET_DATA_ALL = "market_data:all"
    SYMBOLS_UNTRADEABLE = "symbols:untradeable"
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
