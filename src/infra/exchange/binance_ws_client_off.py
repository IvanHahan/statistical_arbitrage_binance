"""Binance Futures WebSocket client using python-binance library.

Provides real-time futures market data streaming via WebSocket using the python-binance library.
This client focuses on futures ticker data streaming with a simple interface.
"""

import asyncio
import json
from typing import Any, Callable, Dict, List, Optional, Union

import aiohttp
from binance_common.configuration import ConfigurationRestAPI
from binance_sdk_derivatives_trading_usds_futures.derivatives_trading_usds_futures import (
    DerivativesTradingUsdsFutures,
)
from binance_sdk_spot.spot import Spot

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
        """Initialize Binance Futures client.

        Args:
            api_key: Binance API key
            secret_key: Binance secret key
            testnet: Whether to use testnet (default False for mainnet)
            rate_limit_config: Rate limiting configuration
            retry_config: Retry configuration
            circuit_breaker_config: Circuit breaker configuration

        Raises:
            ValueError: If API credentials are invalid
        """
        if not config.futures_api_key or not config.futures_secret_key:
            raise ValueError("API key and secret key are required")

        self.config = config

        # Initialize Binance Futures client for REST API
        # Configure base URL for testnet or mainnet
        if self.config.sdk == "futures":
            self._setup_futures()
        else:
            self._setup_spot()

        # WebSocket state
        self._ws_active = False
        self._event_loop: Optional[asyncio.AbstractEventLoop] = None
        self._ws_connections: Dict[str, Any] = {}  # Track open connections by symbol
        self._ws_lock = asyncio.Lock()

        logger.info(f"BinanceFuturesClient initialized (testnet={self.config.testnet})")

    def _setup_futures(self) -> None:
        base_url = (
            "https://testnet.binancefuture.com"
            if self.config.testnet
            else "https://fapi.binance.com"
        )
        binance_config = ConfigurationRestAPI(
            api_key=self.config.futures_api_key,
            api_secret=self.config.futures_secret_key,
            base_path=base_url,
        )
        self._client = DerivativesTradingUsdsFutures(
            config_rest_api=binance_config,
        )

    def _setup_spot(self) -> None:
        base_url = (
            "https://testnet.binance.vision"
            if self.config.testnet
            else "https://api.binance.com"
        )
        binance_config = ConfigurationRestAPI(
            api_key=self.config.spot_api_key,
            api_secret=self.config.spot_secret_key,
            base_path=base_url,
        )
        self._client = Spot(
            config_rest_api=binance_config,
        )

    async def create_connection_with_retry(self, max_retries=60, delay=1.0) -> Any:
        """
        Create websocket connection with retry logic.

        The SDK's create_connection() method returns None when connection fails,
        AND it leaks the aiohttp session. We need to clean it up.
        """
        for attempt in range(max_retries):
            logger.debug(f"Attempt {attempt + 1}/{max_retries} to create connection...")
            conn = await self._client.websocket_streams.create_connection()

            if conn is not None:
                logger.debug("✅ Connection successful")
                return conn

            if attempt < max_retries - 1:
                logger.debug(f"   Retrying in {delay}s...")
                await asyncio.sleep(delay)

        raise ConnectionError(
            f"Failed to create connection after {max_retries} attempts"
        )

    async def close(self) -> None:
        """Close the futures client connection and all WebSocket connections."""
        self._ws_active = False

        # Close all tracked WebSocket connections
        async with self._ws_lock:
            connections_to_close = list(self._ws_connections.values())
            self._ws_connections.clear()

        for connection in connections_to_close:
            try:
                await connection.close_connection(close_session=True)
                logger.debug("Closed WebSocket connection during cleanup")
            except Exception as e:
                logger.warning(f"Error closing WebSocket connection: {e}")

        logger.info("BinanceFuturesClient closed")

    async def watch_ticker(
        self,
        symbols: Union[str, List[str]],
        callback: Optional[Callable] = None,
    ) -> None:
        # Normalize input to list
        symbol_list = [symbols] if isinstance(symbols, str) else symbols

        if not symbol_list:
            raise ValueError("At least one symbol must be provided")

        # Store event loop for callback scheduling
        self._event_loop = asyncio.get_event_loop()

        # Create connection ID for tracking
        connection_id = (
            symbol_list[0]
            if len(symbol_list) == 1
            else "_multi_" + "_".join(sorted(symbol_list))
        )

        connection = None
        try:
            # Create a new WebSocket connection
            # Retry creating connection if it fails
            connection = await self.create_connection_with_retry()
            if connection is None:
                raise BinanceWebSocketClientError(
                    "Failed to create WebSocket connection"
                )
            logger.debug(
                f"Created WebSocket connection for {len(symbol_list)} symbol(s)"
            )

            # Track the connection
            async with self._ws_lock:
                self._ws_connections[connection_id] = connection

            # Subscribe to ticker streams for all symbols
            streams = []
            for symbol in symbol_list:
                if self.config.sdk == "futures":
                    stream = await connection.individual_symbol_book_ticker_streams(
                        symbol=symbol.lower()
                    )
                else:
                    stream = await connection.ticker(  # type: ignore
                        symbol=symbol.upper()
                    )
                streams.append(stream)
                logger.debug(f"Created book ticker stream for {symbol}")

            # Define message handler
            def message_handler(data):
                """Handle incoming book ticker message.

                The data parameter is a Pydantic model from the futures SDK.
                We convert it to a dict for consistency with the callback interface.
                """
                try:
                    if callback and self._event_loop:
                        # Convert Pydantic model to dict
                        if hasattr(data, "model_dump"):
                            data_dict = data.model_dump()
                        elif hasattr(data, "dict"):
                            data_dict = data.dict()
                        else:
                            data_dict = dict(data) if isinstance(data, dict) else {}

                        # Extract symbol from message
                        msg_symbol = data_dict.get("s", "").upper()
                        if msg_symbol:
                            logger.debug(f"Received book ticker for {msg_symbol}")
                            # Schedule callback in the event loop
                            asyncio.run_coroutine_threadsafe(
                                callback(msg_symbol, data_dict), self._event_loop
                            )
                except Exception as e:
                    logger.error(f"Error in WebSocket handler: {e}", exc_info=True)

            # Register message handler on all streams
            if callback:
                for stream in streams:
                    stream.on("message", message_handler)
                logger.info(f"Registered handlers for {len(symbol_list)} symbol(s)")

            logger.info(f"Watching book ticker for: {symbol_list}")

        except Exception as e:
            logger.error(f"Error in watch_ticker: {e}", exc_info=True)
            raise

    def _build_ws_url(self, symbol_list: List[str], update: str) -> str:
        """Build WebSocket URL for combined streams.

        Args:
            symbol_list: List of symbols to subscribe to.
            update: Stream type suffix (e.g., "bookTicker", "markPrice").

        Returns:
            WebSocket URL for combined streams.
        """
        base_ws = (
            "wss://fstream.binance.com"
            if self.config.sdk == "futures"
            else "wss://stream.binance.com:9443"
        )
        streams = "/".join([f"{s.lower()}@{update}" for s in symbol_list])
        url = f"{base_ws}/stream?streams={streams}"
        logger.info(f"Opening raw WebSocket to: {url}")
        return url

    async def _dispatch_callback(
        self, callback: Optional[Callable], symbol: str, data: Dict
    ) -> None:
        """Dispatch callback for incoming WebSocket message.

        Handles both async and sync callbacks safely.

        Args:
            callback: User callback function (async or sync).
            symbol: Symbol from the message.
            data: Message payload data.
        """
        if not callback or not symbol:
            return

        if asyncio.iscoroutinefunction(callback):
            await callback(symbol, data)
        else:

            def run_sync():
                try:
                    callback(symbol, data)  # type: ignore
                except Exception:
                    logger.exception("Error in sync callback")

            await self._event_loop.run_in_executor(None, run_sync)

    async def _process_ws_message(
        self, msg: aiohttp.WSMessage, callback: Optional[Callable]
    ) -> bool:
        """Process a single WebSocket message.

        Args:
            msg: WebSocket message to process.
            callback: User callback for data.

        Returns:
            True to continue loop, False to break.
        """
        if msg.type == aiohttp.WSMsgType.TEXT:
            try:
                payload = json.loads(msg.data)
                data = payload.get("data")
                if not data:
                    return True
                symbol = str(data.get("s", "")).upper()
                if not symbol:
                    stream_path = payload.get("stream", "")
                    symbol = (
                        stream_path.split("@")[0].upper() if "@" in stream_path else ""
                    )
                await self._dispatch_callback(callback, symbol, data)
            except Exception:
                logger.exception("Error processing WebSocket message")
            return True
        elif msg.type == aiohttp.WSMsgType.ERROR:
            logger.error(f"WebSocket error: {msg.data}")
            return False
        elif msg.type == aiohttp.WSMsgType.CLOSE:
            logger.info("WebSocket closed by server")
            return False
        return True

    async def _run_raw_loop(
        self,
        url: str,
        connection_id: str,
        symbol_list: List[str],
        callback: Optional[Callable],
    ) -> None:
        """Run WebSocket listen loop with reconnection.

        Args:
            url: WebSocket URL to connect to.
            connection_id: Connection tracking ID.
            symbol_list: List of symbols being watched.
            callback: User callback for messages.
        """
        backoff = 1.0
        max_backoff = 30.0
        while True:
            async with aiohttp.ClientSession() as session:
                try:
                    async with session.ws_connect(url, heartbeat=30) as ws:
                        async with self._ws_lock:
                            self._ws_connections[connection_id] = ws

                        logger.info(
                            f"Raw WebSocket connected for {len(symbol_list)} symbol(s)"
                        )
                        backoff = 1.0  # reset on successful connect

                        async for msg in ws:
                            should_continue = await self._process_ws_message(
                                msg, callback
                            )
                            if not should_continue:
                                break
                except Exception as e:
                    logger.error(f"Raw WebSocket connection error: {e}")

                # Reconnect with exponential backoff
                logger.info(f"Reconnecting in {backoff:.1f}s...")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)

    async def watch_ticker_raw(
        self,
        symbols: Union[str, List[str]],
        callback: Optional[Callable] = None,
        update: str = "bookTicker",
    ) -> None:
        """Watch tickers using Binance combined streams directly via WebSocket.

        Args:
            symbols: Symbol or list of symbols (e.g., ["BTCUSDT", "ETHUSDT"]).
            callback: Coroutine function `async def cb(symbol, payload_dict)`.
            update: Stream type suffix (default "bookTicker"). Examples: "markPrice".

        Notes:
            - Uses a single socket with auto-reconnection.
            - Futures endpoint used when `config.sdk == "futures"`, else spot endpoint.
        """
        symbol_list = [symbols] if isinstance(symbols, str) else symbols
        if not symbol_list:
            raise ValueError("At least one symbol must be provided")

        self._event_loop = asyncio.get_event_loop()
        url = self._build_ws_url(symbol_list, update)
        connection_id = (
            symbol_list[0]
            if len(symbol_list) == 1
            else "_raw_multi_" + "_".join(sorted(symbol_list))
        )

        await self._run_raw_loop(url, connection_id, symbol_list, callback)

    def get_status(self) -> Dict[str, Any]:
        """Get current WebSocket client status.

        Returns:
            Dictionary containing client status information
        """
        return {
            "testnet": self.config.testnet,
            "client_initialized": self._client is not None,
            "tracked_ws_wrappers": len(self._ws_connections),
            "connection_ids": list(self._ws_connections.keys()),
        }

    async def __aenter__(self):
        """Async context manager entry."""
        await self._ensure_client()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.close()
