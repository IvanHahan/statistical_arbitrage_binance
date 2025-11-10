from abc import abstractmethod
from typing import Callable, Dict, List


class WebsocketExchangeClient:

    @abstractmethod
    async def watch_ticker(
        self, symbols: List[str], callback: Callable[[str, Dict], None]
    ) -> None:
        """Watch ticker updates for given symbols.

        Args:
            symbols: List of trading pair symbols
            callback: Async callback function to handle ticker updates
        """
        raise NotImplementedError("This method should be overridden by subclasses.")

    @abstractmethod
    async def close(self) -> None:
        """Close all WebSocket connections."""
        raise NotImplementedError("This method should be overridden by subclasses.")
