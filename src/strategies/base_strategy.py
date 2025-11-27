"""Base strategy interface and common data structures."""

from abc import ABC, abstractmethod
from typing import Dict, Optional

from src.domain import Candlestick, Signal


class BaseStrategy(ABC):

    strategy_name: str

    @abstractmethod
    async def process(self) -> Optional[Signal]:
        pass

    @abstractmethod
    async def on_tick(self, symbol: str, tick_data: Dict) -> None:
        pass

    def validate_signal(self, signal: Signal) -> bool:
        pass

    def start_listening(self) -> None:
        pass

    def stop_listening(self) -> None:
        pass

    def load_historical_data(self, ticks_histories: Dict[str, Candlestick]) -> None:
        pass
