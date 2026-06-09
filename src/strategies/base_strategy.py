"""Base strategy interface and common data structures."""

from abc import abstractmethod
from typing import Dict, Optional, Set

from src.domain import Candlestick, Signal, TickData
from src.streams.listeners import SymbolEventListener, TickListener


class BaseStrategy(TickListener, SymbolEventListener):

    strategy_name: str
    is_listening: bool = False

    def __init__(self):
        pass

    @abstractmethod
    async def process(self) -> Optional[Signal]:
        pass

    @abstractmethod
    async def on_tick(self, tick: TickData) -> None:
        pass

    def validate_signal(self, signal: Signal) -> bool:
        pass

    def start_listening(self) -> None:
        pass

    def stop_listening(self) -> None:
        pass

    def load_historical_data(self, ticks_histories: Dict[str, Candlestick]) -> None:
        pass

    # SymbolRegistry handlers (override if needed)
    async def on_symbols_added(self, symbols: Set[str]) -> None:
        """Handle symbols entering the canonical set."""
        pass

    async def on_symbols_removed(self, symbols: Set[str]) -> None:
        """Handle symbols leaving the canonical set."""
        pass
