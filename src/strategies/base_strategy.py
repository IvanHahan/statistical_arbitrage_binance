"""Base strategy interface and common data structures."""

from abc import ABC, abstractmethod
from typing import Dict, Optional

from src.domain import Signal
from src.utils.logging import logger


class BaseStrategy(ABC):

    def __init__(self):
        self.strategy_name = self.__class__.__name__
        logger.info(f"Initialized {self.strategy_name}")

    @abstractmethod
    async def analyze(self, market_data: Dict) -> Optional[Signal]:
        pass

    @abstractmethod
    async def on_tick(self, symbol: str, tick_data: Dict) -> None:
        pass

    def validate_signal(self, signal: Signal) -> bool:
        pass
