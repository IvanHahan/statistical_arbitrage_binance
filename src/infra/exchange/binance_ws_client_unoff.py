"""Binance Futures WebSocket client using python-binance library.

Provides real-time futures market data streaming via WebSocket using the python-binance library.
This client focuses on futures ticker data streaming with a simple interface.
"""

import asyncio
from typing import Any, Callable, Dict, List, Optional, Union

from binance.async_client import AsyncClient
from binance.ws.streams import BinanceSocketManager

from src.utils.logging import logger

from .binance_client import BinanceClientConfig


class BinanceWebSocketClientError(Exception):
    """Base exception for Binance WebSocket errors."""

    pass


class BinanceWebSocketClient:
    """WebSocket client for Binance Futures using python-binance library.

    This client provides a simple interface for watching futures ticker data
    via WebSocket connections using the python-binance library.
    """

    def __init__(
        self,
        config: BinanceClientConfig,
    ):
        """Initialize Binance Futures WebSocket client.

        Args:
            api_key: Binance API key
            secret_key: Binance secret key
            testnet: Whether to use testnet (default False for mainnet)

        Raises:
            ValueError: If API credentials are invalid
        """
        if not config.futures_secret_key or not config.futures_api_key:
            raise ValueError("API key and secret key are required")

        self.config = config
        # WebSocket state
        self._client: Optional[AsyncClient] = None
        self._socket_manager: Optional[BinanceSocketManager] = None
        self._event_loop: Optional[asyncio.AbstractEventLoop] = None
        self._active_sockets: Dict[str, Any] = {}

        logger.info(
            f"BinanceWebSocketClient (Futures) initialized (testnet={config.testnet})"
        )

    async def _ensure_client(self) -> None:
        """Ensure async client is initialized for futures."""
        if self._client is None:
            # Determine the futures API endpoint
            if self.config.testnet:
                futures_url = "https://testnet.binancefuture.com"
            else:
                futures_url = "https://fapi.binance.com"

            self._client = await AsyncClient.create(
                api_key=self.config.futures_api_key,
                api_secret=self.config.futures_secret_key,
                testnet=self.config.testnet,
            )
            # Create socket manager with futures=True flag
            self._socket_manager = BinanceSocketManager(self._client, user_timeout=60)
            logger.debug(
                f"AsyncClient and BinanceSocketManager created for futures (url={futures_url})"
            )

    async def watch_ticker(
        self,
        symbols: Union[str, List[str]],
        callback: Optional[Callable] = None,
    ) -> None:
        """Watch futures ticker updates via WebSocket for one or more symbols.

        Args:
            symbols: Single symbol string or list of symbols to watch (e.g., 'BTCUSDT')
            callback: Optional async callback function that receives (symbol, data)
                     where data is the futures book ticker update message

        Raises:
            ValueError: If no symbols are provided
            BinanceWebSocketClientError: If WebSocket connection fails

        Example:
            async def handle_ticker(symbol: str, data: dict):
                print(f"Futures ticker update for {symbol}: {data}")

            client = BinanceWebSocketClient(api_key, secret_key)
            await client.watch_ticker(['BTCUSDT', 'ETHUSDT'], handle_ticker)
        """
        # Normalize input to list
        symbol_list = [symbols] if isinstance(symbols, str) else symbols

        if not symbol_list:
            raise ValueError("At least one symbol must be provided")

        # Ensure client is initialized
        await self._ensure_client()

        # Store event loop for callback scheduling
        self._event_loop = asyncio.get_event_loop()

        # Create connection ID for tracking
        connection_id = (
            symbol_list[0]
            if len(symbol_list) == 1
            else "_multi_" + "_".join(sorted(symbol_list))
        )

        try:
            if self._socket_manager is None:
                raise BinanceWebSocketClientError("Socket manager not initialized")

            # Create multiplex socket for futures book ticker streams
            # Futures streams use lowercase symbols
            # Book ticker stream format: <symbol>@bookTicker
            streams = [f"{symbol.lower()}@bookTicker" for symbol in symbol_list]

            # Use futures_multiplex_socket for futures market
            socket = self._socket_manager.futures_multiplex_socket(streams)

            # Track the socket
            self._active_sockets[connection_id] = socket

            logger.info(f"Starting Futures WebSocket for symbols: {symbol_list}")

            # Start listening to messages
            async with socket as stream:
                logger.debug(
                    f"Futures WebSocket connection established for {len(symbol_list)} symbol(s)"
                )

                while True:
                    msg = await stream.recv()

                    # Handle the message
                    if msg and isinstance(msg, dict):
                        data = msg.get("data", msg)

                        # Extract symbol from the message
                        symbol = data.get("s", "").upper()

                        if symbol and callback:
                            logger.debug(f"Received futures ticker for {symbol}")

                            # Call the callback with symbol and data
                            if asyncio.iscoroutinefunction(callback):
                                await callback(symbol, data)
                            else:
                                callback(symbol, data)

        except asyncio.CancelledError:
            logger.debug(f"WebSocket watch_ticker cancelled for {connection_id}")
            raise
        except Exception as e:
            logger.error(f"Error in watch_ticker: {e}", exc_info=True)
            raise BinanceWebSocketClientError(f"WebSocket error: {e}") from e
        finally:
            # Clean up the socket reference
            if connection_id in self._active_sockets:
                del self._active_sockets[connection_id]
            logger.debug(f"Cleaned up WebSocket connection for {connection_id}")

    async def close(self) -> None:
        """Close the WebSocket client and all active connections."""
        logger.info("Closing BinanceWebSocketClient")

        # Close all active sockets
        for connection_id in list(self._active_sockets.keys()):
            logger.debug(f"Closing socket {connection_id}")
            # Sockets are managed by context manager, just remove reference
            del self._active_sockets[connection_id]

        # Close the client
        if self._client:
            await self._client.close_connection()
            self._client = None
            self._socket_manager = None
            logger.debug("AsyncClient closed")

    def get_status(self) -> Dict[str, Any]:
        """Get current WebSocket client status.

        Returns:
            Dictionary containing client status information
        """
        return {
            "testnet": self.testnet,
            "client_initialized": self._client is not None,
            "active_connections": len(self._active_sockets),
            "connection_ids": list(self._active_sockets.keys()),
        }

    async def __aenter__(self):
        """Async context manager entry."""
        await self._ensure_client()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.close()
