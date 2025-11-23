"""Binance Futures WebSocket client using python-binance library.

Provides real-time futures market data streaming via WebSocket using the python-binance library.
This client focuses on futures ticker data streaming with a simple interface.
"""

import asyncio
from typing import Any, Callable, Dict, List, Optional, Union

from binance.async_client import AsyncClient
from binance.exceptions import ReadLoopClosed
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

    # Configuration constants
    MAX_RETRIES = 5
    BASE_RETRY_WAIT = 1  # seconds
    USER_TIMEOUT = 60  # seconds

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
            self._socket_manager = BinanceSocketManager(
                self._client, user_timeout=self.USER_TIMEOUT
            )
            logger.debug(
                f"AsyncClient and BinanceSocketManager created for futures (url={futures_url})"
            )

    def _normalize_symbols(
        self, symbols: Union[str, List[str]]
    ) -> tuple[List[str], str]:
        """Normalize symbol input and generate connection ID.

        Args:
            symbols: Single symbol or list of symbols

        Returns:
            Tuple of (symbol_list, connection_id)

        Raises:
            ValueError: If no symbols provided
        """
        symbol_list = [symbols] if isinstance(symbols, str) else symbols

        if not symbol_list:
            raise ValueError("At least one symbol must be provided")

        connection_id = (
            symbol_list[0]
            if len(symbol_list) == 1
            else "_multi_" + "_".join(sorted(symbol_list))
        )

        return symbol_list, connection_id

    def _build_streams(self, symbol_list: List[str]) -> List[str]:
        """Build WebSocket stream names from symbols.

        Args:
            symbol_list: List of trading symbols

        Returns:
            List of stream names (e.g., ['btcusdt@bookTicker', 'ethusdt@bookTicker'])
        """
        return [f"{symbol.lower()}@bookTicker" for symbol in symbol_list]

    async def _handle_message(
        self, msg: Dict[str, Any], callback: Optional[Callable]
    ) -> None:
        """Process a single WebSocket message.

        Args:
            msg: Message dict from WebSocket stream
            callback: Optional async/sync callback to invoke with (symbol, data)
        """
        if not msg or not isinstance(msg, dict):
            return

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

    async def _listen_to_stream(
        self, stream: Any, callback: Optional[Callable], connection_id: str
    ) -> None:
        """Listen to WebSocket stream and process messages.

        Args:
            stream: WebSocket stream context manager
            callback: Callback function for messages
            connection_id: Connection identifier for logging

        Raises:
            ReadLoopClosed: If stream read loop closes
        """
        logger.debug(f"WebSocket stream connected for {connection_id}")

        async with stream as ws_stream:
            while True:
                try:
                    msg = await ws_stream.recv()
                    await self._handle_message(msg, callback)

                except ReadLoopClosed as e:
                    logger.warning(f"Read loop closed for {connection_id}: {e}")
                    raise

    async def _reconnect_with_backoff(
        self, retry_count: int, connection_id: str
    ) -> float:
        """Handle reconnection delay with exponential backoff.

        Args:
            retry_count: Current retry attempt number
            connection_id: Connection identifier for logging

        Returns:
            Wait time in seconds

        Raises:
            BinanceWebSocketClientError: If max retries exceeded
        """
        if retry_count >= self.MAX_RETRIES:
            logger.error(
                f"Max retries ({self.MAX_RETRIES}) reached for {connection_id}"
            )
            raise BinanceWebSocketClientError(
                f"WebSocket connection failed after {self.MAX_RETRIES} retries"
            )

        wait_time = self.BASE_RETRY_WAIT * (2 ** (retry_count - 1))
        logger.warning(
            f"Connection failed for {connection_id}, retrying in {wait_time}s "
            f"(attempt {retry_count}/{self.MAX_RETRIES})"
        )
        await asyncio.sleep(wait_time)
        return wait_time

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
            BinanceWebSocketClientError: If WebSocket connection fails after retries

        Example:
            async def handle_ticker(symbol: str, data: dict):
                print(f"Futures ticker update for {symbol}: {data}")

            client = BinanceWebSocketClient(api_key, secret_key)
            await client.watch_ticker(['BTCUSDT', 'ETHUSDT'], handle_ticker)
        """
        # Normalize input
        symbol_list, connection_id = self._normalize_symbols(symbols)

        # Ensure client is initialized
        await self._ensure_client()
        self._event_loop = asyncio.get_event_loop()

        if self._socket_manager is None:
            raise BinanceWebSocketClientError("Socket manager not initialized")

        # Build streams
        streams = self._build_streams(symbol_list)
        logger.info(f"Starting WebSocket for symbols: {symbol_list}")

        try:
            retry_count = 0

            while True:
                try:
                    # Create socket for this connection attempt
                    socket = self._socket_manager.futures_multiplex_socket(streams)
                    self._active_sockets[connection_id] = socket

                    # Listen to stream (blocking until error)
                    await self._listen_to_stream(socket, callback, connection_id)

                    # If we get here, stream ended normally (shouldn't happen)
                    logger.info(f"WebSocket stream ended for {connection_id}")
                    retry_count = 0  # Reset retry count on successful message handling
                    break

                except (ReadLoopClosed, BinanceWebSocketClientError) as e:
                    retry_count += 1

                    try:
                        await self._reconnect_with_backoff(retry_count, connection_id)
                    except BinanceWebSocketClientError:
                        raise

                    # Reset connection for retry
                    await self.close()
                    await self._ensure_client()

        except asyncio.CancelledError:
            logger.debug(f"WebSocket watch_ticker cancelled for {connection_id}")
            raise

        except BinanceWebSocketClientError:
            raise

        except Exception as e:
            logger.error(f"Unexpected error in watch_ticker: {e}", exc_info=True)
            raise BinanceWebSocketClientError(f"WebSocket error: {e}") from e

        finally:
            # Clean up
            if connection_id in self._active_sockets:
                del self._active_sockets[connection_id]
            logger.debug(f"Cleaned up WebSocket connection for {connection_id}")

    async def close(self) -> None:
        """Close the WebSocket client and all active connections."""
        logger.info("Closing BinanceWebSocketClient")

        # Close all active sockets
        for connection_id in list(self._active_sockets.keys()):
            logger.debug(f"Closing socket {connection_id}")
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
            "testnet": self.config.testnet,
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
        await self.close()  # Close all active sockets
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
