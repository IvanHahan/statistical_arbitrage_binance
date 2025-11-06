"""
Price listener module for real-time WebSocket updates.
"""

import asyncio
from typing import Any, Callable, Dict, List, Optional

from binance import AsyncClient, BinanceSocketManager
from loguru import logger


class PriceListener:
    """Listens to real-time price updates from Binance using WebSocket."""

    def __init__(self, api_key: str, api_secret: str, testnet: bool = False):
        """
        Initialize PriceListener.

        Args:
            api_key: Binance API key
            api_secret: Binance API secret
            testnet: Whether to use testnet
        """
        self.api_key = api_key
        self.api_secret = api_secret
        self.testnet = testnet
        self.client: Optional[AsyncClient] = None
        self.bsm: Optional[BinanceSocketManager] = None
        self.active_streams = {}
        logger.info(f"PriceListener initialized (testnet: {testnet})")

    async def connect(self):
        """Establish connection to Binance."""
        try:
            self.client = await AsyncClient.create(
                api_key=self.api_key, api_secret=self.api_secret, testnet=self.testnet
            )
            self.bsm = BinanceSocketManager(self.client)
            logger.info("Connected to Binance WebSocket")
        except Exception as e:
            logger.error(f"Failed to connect: {e}")
            raise

    async def disconnect(self):
        """Close connection to Binance."""
        if self.client:
            await self.client.close_connection()
            logger.info("Disconnected from Binance WebSocket")

    async def listen_trade_stream(
        self,
        symbol: str,
        callback: Callable[[Dict[str, Any]], None],
        max_retries: int = 5,
        retry_delay: int = 5,
    ):
        """
        Listen to trade stream for a symbol with automatic reconnection.

        Args:
            symbol: Trading pair symbol (e.g., 'btcusdt')
            callback: Function to call with trade data
            max_retries: Maximum number of reconnection attempts (0 for infinite)
            retry_delay: Delay in seconds between reconnection attempts
        """
        retry_count = 0

        while max_retries == 0 or retry_count < max_retries:
            try:
                if not self.client or not self.bsm:
                    await self.connect()

                ts = self.bsm.trade_socket(symbol.lower())
                async with ts as tscm:
                    logger.info(f"Listening to trade stream for {symbol}")
                    retry_count = 0  # Reset retry count on successful connection

                    while True:
                        try:
                            msg = await tscm.recv()
                            callback(msg)
                        except Exception as recv_error:
                            logger.warning(
                                f"Error receiving message for {symbol}: {recv_error}"
                            )
                            raise  # Re-raise to trigger reconnection

            except Exception as e:
                retry_count += 1
                logger.error(f"Error in trade stream for {symbol}: {e}")

                if max_retries > 0 and retry_count >= max_retries:
                    logger.error(
                        f"Max retries ({max_retries}) reached for {symbol}. Giving up."
                    )
                    raise

                logger.info(
                    f"Reconnecting in {retry_delay} seconds... (attempt {retry_count})"
                )
                await asyncio.sleep(retry_delay)

                # Reset connection
                try:
                    await self.disconnect()
                except Exception:
                    pass

                self.client = None
                self.bsm = None

    async def listen_ticker_stream(
        self,
        symbol: str,
        callback: Callable[[Dict[str, Any]], None],
        max_retries: int = 5,
        retry_delay: int = 5,
    ):
        """
        Listen to ticker stream for a symbol (24hr rolling window) with automatic reconnection.

        Args:
            symbol: Trading pair symbol (e.g., 'btcusdt')
            callback: Function to call with ticker data
            max_retries: Maximum number of reconnection attempts (0 for infinite)
            retry_delay: Delay in seconds between reconnection attempts
        """
        retry_count = 0

        while max_retries == 0 or retry_count < max_retries:
            try:
                if not self.client or not self.bsm:
                    await self.connect()

                ts = self.bsm.symbol_ticker_socket(symbol.lower())
                async with ts as tscm:
                    logger.info(f"Listening to ticker stream for {symbol}")
                    retry_count = 0  # Reset retry count on successful connection

                    while True:
                        try:
                            msg = await tscm.recv()
                            callback(msg)
                        except Exception as recv_error:
                            logger.warning(
                                f"Error receiving message for {symbol}: {recv_error}"
                            )
                            raise  # Re-raise to trigger reconnection

            except Exception as e:
                retry_count += 1
                logger.error(f"Error in ticker stream for {symbol}: {e}")

                if max_retries > 0 and retry_count >= max_retries:
                    logger.error(
                        f"Max retries ({max_retries}) reached for {symbol}. Giving up."
                    )
                    raise

                logger.info(
                    f"Reconnecting in {retry_delay} seconds... (attempt {retry_count})"
                )
                await asyncio.sleep(retry_delay)

                # Reset connection
                try:
                    await self.disconnect()
                except Exception:
                    pass

                self.client = None
                self.bsm = None

    async def listen_kline_stream(
        self,
        symbol: str,
        interval: str,
        callback: Callable[[Dict[str, Any]], None],
        max_retries: int = 5,
        retry_delay: int = 5,
    ):
        """
        Listen to kline/candlestick stream for a symbol with automatic reconnection.

        Args:
            symbol: Trading pair symbol (e.g., 'btcusdt')
            interval: Kline interval (e.g., '1m', '5m', '1h', '1d')
            callback: Function to call with kline data
            max_retries: Maximum number of reconnection attempts (0 for infinite)
            retry_delay: Delay in seconds between reconnection attempts
        """
        retry_count = 0

        while max_retries == 0 or retry_count < max_retries:
            try:
                if not self.client or not self.bsm:
                    await self.connect()

                ts = self.bsm.kline_socket(symbol.lower(), interval=interval)
                async with ts as tscm:
                    logger.info(f"Listening to kline stream for {symbol} ({interval})")
                    retry_count = 0  # Reset retry count on successful connection

                    while True:
                        try:
                            msg = await tscm.recv()
                            callback(msg)
                        except Exception as recv_error:
                            logger.warning(
                                f"Error receiving message for {symbol}: {recv_error}"
                            )
                            raise  # Re-raise to trigger reconnection

            except Exception as e:
                retry_count += 1
                logger.error(f"Error in kline stream for {symbol}: {e}")

                if max_retries > 0 and retry_count >= max_retries:
                    logger.error(
                        f"Max retries ({max_retries}) reached for {symbol}. Giving up."
                    )
                    raise

                logger.info(
                    f"Reconnecting in {retry_delay} seconds... (attempt {retry_count})"
                )
                await asyncio.sleep(retry_delay)

                # Reset connection
                try:
                    await self.disconnect()
                except Exception:
                    pass

                self.client = None
                self.bsm = None

    async def listen_depth_stream(
        self,
        symbol: str,
        callback: Callable[[Dict[str, Any]], None],
        max_retries: int = 5,
        retry_delay: int = 5,
    ):
        """
        Listen to order book depth stream for a symbol with automatic reconnection.

        Args:
            symbol: Trading pair symbol (e.g., 'btcusdt')
            callback: Function to call with depth data
            max_retries: Maximum number of reconnection attempts (0 for infinite)
            retry_delay: Delay in seconds between reconnection attempts
        """
        retry_count = 0

        while max_retries == 0 or retry_count < max_retries:
            try:
                if not self.client or not self.bsm:
                    await self.connect()

                ts = self.bsm.depth_socket(symbol.lower())
                async with ts as tscm:
                    logger.info(f"Listening to depth stream for {symbol}")
                    retry_count = 0  # Reset retry count on successful connection

                    while True:
                        try:
                            msg = await tscm.recv()
                            callback(msg)
                        except Exception as recv_error:
                            logger.warning(
                                f"Error receiving message for {symbol}: {recv_error}"
                            )
                            raise  # Re-raise to trigger reconnection

            except Exception as e:
                retry_count += 1
                logger.error(f"Error in depth stream for {symbol}: {e}")

                if max_retries > 0 and retry_count >= max_retries:
                    logger.error(
                        f"Max retries ({max_retries}) reached for {symbol}. Giving up."
                    )
                    raise

                logger.info(
                    f"Reconnecting in {retry_delay} seconds... (attempt {retry_count})"
                )
                await asyncio.sleep(retry_delay)

                # Reset connection
                try:
                    await self.disconnect()
                except Exception:
                    pass

                self.client = None
                self.bsm = None

    async def listen_multiplex_stream(
        self,
        symbols: List[str],
        stream_type: str,
        callback: Callable[[Dict[str, Any]], None],
        interval: Optional[str] = None,
        max_retries: int = 5,
        retry_delay: int = 5,
    ):
        """
        Listen to multiple symbols at once with automatic reconnection.

        Args:
            symbols: List of trading pair symbols
            stream_type: Type of stream ('trade', 'ticker', 'kline', 'depth')
            callback: Function to call with stream data
            interval: Kline interval (required if stream_type is 'kline')
            max_retries: Maximum number of reconnection attempts (0 for infinite)
            retry_delay: Delay in seconds between reconnection attempts
        """
        retry_count = 0

        while max_retries == 0 or retry_count < max_retries:
            try:
                if not self.client or not self.bsm:
                    await self.connect()

                streams = []
                for symbol in symbols:
                    symbol_lower = symbol.lower()
                    if stream_type == "trade":
                        streams.append(f"{symbol_lower}@trade")
                    elif stream_type == "ticker":
                        streams.append(f"{symbol_lower}@ticker")
                    elif stream_type == "kline":
                        if not interval:
                            raise ValueError("interval is required for kline stream")
                        streams.append(f"{symbol_lower}@kline_{interval}")
                    elif stream_type == "depth":
                        streams.append(f"{symbol_lower}@depth")
                    else:
                        raise ValueError(f"Unknown stream type: {stream_type}")

                ms = self.bsm.multiplex_socket(streams)
                async with ms as mscm:
                    logger.info(f"Listening to multiplex stream: {streams}")
                    retry_count = 0  # Reset retry count on successful connection

                    while True:
                        try:
                            msg = await mscm.recv()
                            callback(msg)
                        except Exception as recv_error:
                            logger.warning(
                                f"Error receiving message from multiplex stream: {recv_error}"
                            )
                            raise  # Re-raise to trigger reconnection

            except Exception as e:
                retry_count += 1
                logger.error(f"Error in multiplex stream: {e}")

                if max_retries > 0 and retry_count >= max_retries:
                    logger.error(
                        f"Max retries ({max_retries}) reached for multiplex stream. Giving up."
                    )
                    raise

                logger.info(
                    f"Reconnecting in {retry_delay} seconds... (attempt {retry_count})"
                )
                await asyncio.sleep(retry_delay)

                # Reset connection
                try:
                    await self.disconnect()
                except Exception:
                    pass

                self.client = None
                self.bsm = None

    async def get_current_price(self, symbol: str) -> float:
        """
        Get current price for a symbol (async version).

        Args:
            symbol: Trading pair symbol

        Returns:
            float: Current price
        """
        if not self.client:
            await self.connect()

        try:
            ticker = await self.client.get_symbol_ticker(symbol=symbol.upper())
            price = float(ticker["price"])
            logger.info(f"Current price for {symbol}: {price}")
            return price
        except Exception as e:
            logger.error(f"Failed to get price for {symbol}: {e}")
            raise


class SimplePriceListener:
    """Simple synchronous price listener for basic use cases."""

    def __init__(self, api_key: str, api_secret: str, testnet: bool = False):
        """
        Initialize SimplePriceListener.

        Args:
            api_key: Binance API key
            api_secret: Binance API secret
            testnet: Whether to use testnet
        """
        self.listener = PriceListener(api_key, api_secret, testnet)

    def start_price_stream(
        self,
        symbol: str,
        callback: Callable[[Dict[str, Any]], None],
        stream_type: str = "trade",
    ):
        """
        Start listening to price updates (blocking).

        Args:
            symbol: Trading pair symbol
            callback: Function to call with price data
            stream_type: Type of stream ('trade', 'ticker', 'kline', 'depth')
        """

        async def run():
            if stream_type == "trade":
                await self.listener.listen_trade_stream(symbol, callback)
            elif stream_type == "ticker":
                await self.listener.listen_ticker_stream(symbol, callback)
            else:
                raise ValueError(f"Unsupported stream type: {stream_type}")

        try:
            asyncio.run(run())
        except KeyboardInterrupt:
            logger.info("Price stream stopped by user")
        finally:
            asyncio.run(self.listener.disconnect())
