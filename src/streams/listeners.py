"""Declarative stream listener interfaces and helpers.

Provides mixin classes and subscriber helpers for components that consume
 typed stream data.

The ``TickSubscriber`` is injected into each component. The component calls
``subscribe(symbol)`` / ``unsubscribe(symbol)`` explicitly in its own
``on_symbols_added`` / ``on_symbols_removed``. The subscriber handles
parsing (``json.loads`` → ``TickData``) and stream naming.

Similarly, ``PositionCloseSubscriber``, ``PairsUpdateSubscriber``,
``ExecutedTradesSubscriber``, and ``DiscoveryCompletedSubscriber`` wrap
stream key formatting, parsing, and callback invocation so that ``runner.py``
is free of scattered ``register_callback`` boilerplate.

Example::

    class MyStrategy(BaseStrategy, TickListener, SymbolEventListener):
        def __init__(self, ...):
            self.tick_subscriber: Optional[TickSubscriber] = None

        def set_tick_subscriber(self, subscriber: TickSubscriber) -> None:
            self.tick_subscriber = subscriber

        async def on_symbols_added(self, symbols: Set[str]) -> None:
            for symbol in symbols:
                self.price_trackers[symbol] = PriceTracker(...)
                if self.tick_subscriber:
                    self.tick_subscriber.subscribe(symbol)

        async def on_symbols_removed(self, symbols: Set[str]) -> None:
            for symbol in symbols:
                self.price_trackers.pop(symbol, None)
                if self.tick_subscriber:
                    self.tick_subscriber.unsubscribe(symbol)

        async def on_tick(self, tick: TickData) -> None:
            ...

    subscriber = TickSubscriber(consumer, strategy)
    strategy.set_tick_subscriber(subscriber)
    subscriber.subscribe("BTCUSDT")
"""

import json
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional, Set

from src.domain import Position, Signal, TickData
from src.streams.consumer import BaseConsumer
from src.utils.logging import logger


# ---------------------------------------------------------------------------
# Shared parsers
# ---------------------------------------------------------------------------


def parse_tick_data(raw: dict) -> TickData:
    """Parse raw stream payload into TickData."""
    return TickData(**json.loads(raw["data"]))


def parse_symbol_event(raw: dict) -> Set[str]:
    """Parse raw stream payload into a set of symbols."""
    payload = json.loads(raw["data"])
    return set(payload.get("symbols", []))


def parse_position(raw: dict) -> Position:
    """Parse raw stream payload into Position."""
    return Position(**json.loads(raw["data"]))


def parse_signal(raw: dict) -> Signal:
    """Parse raw stream payload into Signal."""
    return Signal(**json.loads(raw["data"]))


def parse_json_data(raw: dict) -> dict:
    """Parse raw stream payload as plain JSON dict."""
    return json.loads(raw["data"])


# ---------------------------------------------------------------------------
# Stream key constants
# ---------------------------------------------------------------------------


class StreamKey:
    """Centralized stream key patterns."""

    MARKET_DATA = "market_data:{symbol}"
    SYMBOLS_ADDED = "symbols:added"
    SYMBOLS_REMOVED = "symbols:removed"
    PAIRS_UPDATED = "pairs:updated"
    DISCOVERY_COMPLETED = "discovery:completed"
    EXECUTED_TRADES = "executed_trades"
    TRADE_ON_DEMAND = "trade_on_demand"
    POSITIONS_CLOSED = "positions:closed:{strategy}"
    SIGNALS = "signals:{strategy}"

    @classmethod
    def market_data(cls, symbol: str) -> str:
        return cls.MARKET_DATA.format(symbol=symbol)

    @classmethod
    def positions_closed(cls, strategy: str) -> str:
        return cls.POSITIONS_CLOSED.format(strategy=strategy)

    @classmethod
    def signals(cls, strategy: str) -> str:
        return cls.SIGNALS.format(strategy=strategy)


# ---------------------------------------------------------------------------
# Listener mixins
# ---------------------------------------------------------------------------


class TickListener(ABC):
    """Mixin for components that consume parsed TickData.

    Subclasses must implement ``subscribed_symbols``.
    The actual stream registration is done via a :class:`TickSubscriber`
    that the component controls.
    """

    @property
    @abstractmethod
    def subscribed_symbols(self) -> Set[str]:
        """Symbols this listener wants tick data for.

        Used for initial wiring and health-checks. The component is still
        responsible for calling ``TickSubscriber.subscribe`` / ``unsubscribe``
        when its symbol set changes dynamically.
        """
        ...

    async def on_tick(self, tick: TickData) -> None:
        """Called with a parsed TickData. Override to handle ticks."""
        pass


class SymbolEventListener(ABC):
    """Mixin for components that react to symbol registry changes."""

    async def on_symbols_added(self, symbols: Set[str]) -> None:
        """Called when symbols enter the canonical set.

        Use this to create price trackers and subscribe to tick streams
        via ``self.tick_subscriber.subscribe(symbol)``.
        """
        pass

    async def on_symbols_removed(self, symbols: Set[str]) -> None:
        """Called when symbols leave the canonical set.

        Use this to clean up per-symbol state and unsubscribe from tick
        streams via ``self.tick_subscriber.unsubscribe(symbol)``.
        """
        pass


class PositionCloseListener(ABC):
    """Mixin for components that react to position close events."""

    @property
    @abstractmethod
    def strategy_name(self) -> str:
        """Strategy name used to build the stream key."""
        ...

    async def on_position_closed(self, position: Position) -> None:
        """Called when a position is closed.

        Override to handle position close lifecycle events (e.g. clean up
        obsolete pairs after the last open position for a pair closes).
        """
        pass


class PairDiscoveryListener(ABC):
    """Mixin for components that react to pair discovery updates."""

    async def on_discovered_pairs(self, event: dict) -> None:
        """Called when the pair discovery job publishes new pairs.

        Override to handle pair updates (e.g. activate newly discovered
        pairs, mark undiscovered pairs as obsolete).
        """
        pass


class ExecutedTradesListener(ABC):
    """Mixin for components that react to executed trade events."""

    async def on_position_opened(self, symbols: List[str]) -> None:
        """Called when a position is opened from the executed trades stream."""
        pass

    async def on_position_closed(self, symbols: List[str]) -> None:
        """Called when a position is closed from the executed trades stream."""
        pass


class DiscoveryCompletedListener(ABC):
    """Mixin for components that react to discovery completion events."""

    async def on_discovery_completed(self, event: dict) -> None:
        """Called when the pair discovery job completes a run."""
        pass


class TradeSignalListener(ABC):
    """Mixin for components that react to trade-on-demand signals."""

    async def on_trade_signal(self, signal: Signal) -> None:
        """Called with a parsed Signal from the trade_on_demand stream."""
        pass


# ---------------------------------------------------------------------------
# Subscriber helpers
# ---------------------------------------------------------------------------


class _BaseSubscriber:
    """Base class for stream subscribers.

    Wraps a consumer + listener.  Handles stream key formatting,
    parsing, and callback lifecycle.
    """

    def __init__(self, consumer: BaseConsumer, listener: Any):
        self.consumer = consumer
        self.listener = listener

    def _safe_call(self, coro: Any, context: str) -> Any:
        """Wrap an awaitable in error logging."""

        async def wrapper(*args, **kwargs):
            try:
                return await coro(*args, **kwargs)
            except Exception as e:
                logger.error(
                    f"Error in {self.listener.__class__.__name__}.{context}: {e}",
                    exc_info=True,
                )

        return wrapper


class TickSubscriber(_BaseSubscriber):
    """Helper that wraps a consumer + listener for tick stream subscriptions.

    The component calls :meth:`subscribe` / :meth:`unsubscribe` explicitly.
    The subscriber handles:
    1. Formatting stream keys (``market_data:{symbol}``)
    2. Parsing raw stream data into ``TickData``
    3. Invoking ``listener.on_tick(tick)``
    """

    def __init__(
        self,
        consumer: BaseConsumer,
        listener: TickListener,
        stream_prefix: str = "market_data",
    ):
        super().__init__(consumer, listener)
        self.stream_prefix = stream_prefix
        self._callback = self._make_callback()

    def subscribe(self, symbol: str) -> None:
        """Register tick stream for *symbol*."""
        stream = StreamKey.market_data(symbol)
        self.consumer.register_callback(stream, self._callback, parser=parse_tick_data)
        logger.debug(
            f"Subscribed {self.listener.__class__.__name__} to {stream}"
        )

    def unsubscribe(self, symbol: str) -> None:
        """Unregister tick stream for *symbol*."""
        stream = StreamKey.market_data(symbol)
        try:
            self.consumer.unregister_callback(stream, self._callback)
            logger.debug(
                f"Unsubscribed {self.listener.__class__.__name__} from {stream}"
            )
        except Exception as e:
            logger.warning(
                f"Error unsubscribing {self.listener.__class__.__name__} from {stream}: {e}"
            )

    def _make_callback(self) -> Callable:
        """Build a callback that invokes ``listener.on_tick`` with parsed TickData."""
        listener = self.listener
        safe = self._safe_call

        async def callback(tick: TickData) -> None:
            await safe(listener.on_tick(tick), "on_tick")()

        return callback


class PositionCloseSubscriber(_BaseSubscriber):
    """Subscriber for ``positions:closed:{strategy}`` events.

    Parses raw dict → Position and calls ``listener.on_position_closed``.
    """

    def __init__(self, consumer: BaseConsumer, listener: PositionCloseListener):
        super().__init__(consumer, listener)
        self._stream = StreamKey.positions_closed(listener.strategy_name)
        self._callback = self._make_callback()

    def subscribe(self) -> None:
        """Register on the position-closed stream."""
        self.consumer.register_callback(
            self._stream, self._callback, parser=parse_position
        )
        logger.debug(
            f"Subscribed {self.listener.__class__.__name__} to {self._stream}"
        )

    def unsubscribe(self) -> None:
        """Unregister from the position-closed stream."""
        try:
            self.consumer.unregister_callback(self._stream, self._callback)
        except Exception:
            pass

    def _make_callback(self) -> Callable:
        """Build callback that invokes ``listener.on_position_closed``."""
        listener = self.listener
        safe = self._safe_call

        async def callback(position: Position) -> None:
            await safe(listener.on_position_closed(position), "on_position_closed")()

        return callback


class PairDiscoverySubscriber(_BaseSubscriber):
    """Subscriber for ``pairs:updated`` events.

    Parses raw dict → JSON event and calls ``listener.on_discovered_pairs``.
    """

    def __init__(self, consumer: BaseConsumer, listener: PairDiscoveryListener):
        super().__init__(consumer, listener)
        self._callback = self._make_callback()

    def subscribe(self) -> None:
        """Register on the pairs-updated stream."""
        self.consumer.register_callback(
            StreamKey.PAIRS_UPDATED, self._callback, parser=parse_json_data
        )
        logger.debug(
            f"Subscribed {self.listener.__class__.__name__} to {StreamKey.PAIRS_UPDATED}"
        )

    def unsubscribe(self) -> None:
        """Unregister from the pairs-updated stream."""
        try:
            self.consumer.unregister_callback(StreamKey.PAIRS_UPDATED, self._callback)
        except Exception:
            pass

    def _make_callback(self) -> Callable:
        """Build callback that invokes ``listener.on_discovered_pairs``."""
        listener = self.listener
        safe = self._safe_call

        async def callback(event: dict) -> None:
            await safe(listener.on_discovered_pairs(event), "on_discovered_pairs")()

        return callback


class ExecutedTradesSubscriber(_BaseSubscriber):
    """Subscriber for ``executed_trades`` events.

    Parses raw dict → Position, routes to ``on_position_opened`` or
    ``on_position_closed`` based on position status.
    """

    def __init__(self, consumer: BaseConsumer, listener: ExecutedTradesListener):
        super().__init__(consumer, listener)
        self._callback = self._make_callback()

    def subscribe(self) -> None:
        """Register on the executed_trades stream."""
        self.consumer.register_callback(
            StreamKey.EXECUTED_TRADES, self._callback, parser=parse_position
        )
        logger.debug(
            f"Subscribed {self.listener.__class__.__name__} to {StreamKey.EXECUTED_TRADES}"
        )

    def unsubscribe(self) -> None:
        """Unregister from the executed_trades stream."""
        try:
            self.consumer.unregister_callback(StreamKey.EXECUTED_TRADES, self._callback)
        except Exception:
            pass

    def _make_callback(self) -> Callable:
        """Build callback that routes to ``on_position_opened`` / ``on_position_closed``."""
        listener = self.listener
        safe = self._safe_call

        async def callback(position: Position) -> None:
            symbols = [leg.symbol for leg in position.legs]
            if position.status in ("OPEN", "PARTIALLY_FILLED"):
                await safe(
                    listener.on_position_opened(symbols), "on_position_opened"
                )()
            elif position.status in ("CLOSED", "FAILED"):
                await safe(
                    listener.on_position_closed(symbols), "on_position_closed"
                )()

        return callback


class DiscoveryCompletedSubscriber(_BaseSubscriber):
    """Subscriber for ``discovery:completed`` events.

    Parses raw dict → JSON event and calls ``listener.on_discovery_completed``.
    """

    def __init__(
        self, consumer: BaseConsumer, listener: DiscoveryCompletedListener
    ):
        super().__init__(consumer, listener)
        self._callback = self._make_callback()

    def subscribe(self) -> None:
        """Register on the discovery-completed stream."""
        self.consumer.register_callback(
            StreamKey.DISCOVERY_COMPLETED, self._callback, parser=parse_json_data
        )
        logger.debug(
            f"Subscribed {self.listener.__class__.__name__} to {StreamKey.DISCOVERY_COMPLETED}"
        )

    def unsubscribe(self) -> None:
        """Unregister from the discovery-completed stream."""
        try:
            self.consumer.unregister_callback(
                StreamKey.DISCOVERY_COMPLETED, self._callback
            )
        except Exception:
            pass

    def _make_callback(self) -> Callable:
        """Build callback that invokes ``listener.on_discovery_completed``."""
        listener = self.listener
        safe = self._safe_call

        async def callback(event: dict) -> None:
            await safe(
                listener.on_discovery_completed(event), "on_discovery_completed"
            )()

        return callback


class TradeSignalSubscriber(_BaseSubscriber):
    """Subscriber for ``trade_on_demand`` events.

    Parses raw dict → Signal and calls ``listener.on_trade_signal``.
    """

    def __init__(self, consumer: BaseConsumer, listener: TradeSignalListener):
        super().__init__(consumer, listener)
        self._callback = self._make_callback()

    def subscribe(self) -> None:
        """Register on the trade_on_demand stream."""
        self.consumer.register_callback(
            StreamKey.TRADE_ON_DEMAND, self._callback, parser=parse_signal
        )
        logger.debug(
            f"Subscribed {self.listener.__class__.__name__} to {StreamKey.TRADE_ON_DEMAND}"
        )

    def unsubscribe(self) -> None:
        """Unregister from the trade_on_demand stream."""
        try:
            self.consumer.unregister_callback(
                StreamKey.TRADE_ON_DEMAND, self._callback
            )
        except Exception:
            pass

    def _make_callback(self) -> Callable:
        """Build callback that invokes ``listener.on_trade_signal``."""
        listener = self.listener
        safe = self._safe_call

        async def callback(signal: Signal) -> None:
            await safe(listener.on_trade_signal(signal), "on_trade_signal")()

        return callback
