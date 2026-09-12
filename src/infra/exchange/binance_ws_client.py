"""Binance WebSocket client for real-time market data streaming.

Uses the websockets library for reliable, auto-pinging WebSocket connections.
Consumes Binance combined streams (e.g., wss://fstream.binance.com/stream?streams=...).
"""

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Union

import websockets
from websockets.exceptions import ConnectionClosed

from src.domain import TickData
from src.services.market_data_feed import MarketDataFeed, TickCallback
from src.utils.logging import logger

from .binance_client import BinanceClientConfig


class BinanceWebSocketClientError(Exception):
    """Base exception for Binance WebSocket errors."""

    pass


class BinanceWebSocketClient:
    """Lightweight WebSocket client for Binance combined streams.

    Implements :class:`~src.services.market_data_feed.MarketDataFeed`.
    """

    def __init__(self, config: BinanceClientConfig):
        self.config = config
        self._stop = asyncio.Event()
        self._active_ws: set[Any] = set()

        logger.info(f"BinanceWebSocketClient initialized (mode={config.mode})")

    @staticmethod
    def _build_ws_url(
        symbol_list: List[str], update: str, is_futures: bool, mode: str = "testnet"
    ) -> str:
        """Build Binance combined stream URL."""
        if mode == "testnet":
            base = (
                "wss://stream.binancefuture.com"
                if is_futures
                else "wss://testnet.binance.vision"
            )
        else:
            base = (
                "wss://fstream.binance.com"
                if is_futures
                else "wss://stream.binance.com:9443"
            )
        streams = "/".join(f"{s.lower()}@{update}" for s in symbol_list)
        return f"{base}/stream?streams={streams}"

    @staticmethod
    def parse_book_ticker(symbol: str, ticker: dict) -> TickData:
        """Normalize Binance ``bookTicker`` payload to :class:`TickData`."""
        ts_raw = ticker.get("E")
        if ts_raw is not None:
            timestamp = int(ts_raw)
        else:
            timestamp = int(datetime.now(timezone.utc).timestamp() * 1000)
        return TickData(
            symbol=ticker.get("s", symbol),
            timestamp=timestamp,
            bid_volume=float(ticker.get("B", 0)),
            ask_volume=float(ticker.get("A", 0)),
            price=(float(ticker["b"]) + float(ticker["a"])) / 2,
            volume=float(ticker.get("B", 0)) + float(ticker.get("A", 0)),
            bid=float(ticker["b"]),
            ask=float(ticker["a"]),
        )

    async def close(self) -> None:
        """Signal shutdown and close any active WebSocket."""
        self._stop.set()
        for ws in list(self._active_ws):
            try:
                await ws.close()
            except Exception as e:
                logger.debug(f"Error closing websocket: {e}")
        self._active_ws.clear()
        self._stop.clear()
        logger.info("BinanceWebSocketClient closed")

    async def watch_ticker(
        self,
        symbols: Union[str, List[str]],
        callback: Optional[TickCallback] = None,
        update: str = "bookTicker",
    ) -> None:
        """Subscribe to Binance combined WebSocket streams.

        Runs until ``close()`` is called. Reconnects automatically on disconnect.

        Args:
            symbols: Symbol or list of symbols (e.g., ["BTCUSDT", "ETHUSDT"]).
            callback: ``async def cb(symbol: str, tick: TickData)`` per tick.
            update: Stream type suffix (default "bookTicker").
        """
        symbol_list = [symbols] if isinstance(symbols, str) else symbols
        if not symbol_list:
            raise ValueError("At least one symbol must be provided")

        url = self._build_ws_url(
            symbol_list, update, self.config.sdk == "futures", self.config.mode
        )
        logger.info(f"WebSocket subscribing: {url}")

        backoff = 1.0
        max_backoff = 30.0

        while not self._stop.is_set():
            ws = None
            try:
                async with websockets.connect(
                    url,
                    ping_interval=20,
                    ping_timeout=10,
                ) as ws:
                    self._active_ws.add(ws)
                    logger.info(f"WebSocket connected for {len(symbol_list)} symbol(s)")
                    backoff = 1.0

                    while not self._stop.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue

                        try:
                            payload = json.loads(raw)
                            data = payload.get("data")
                            if not data:
                                continue

                            symbol = str(data.get("s", "")).upper()
                            if not symbol:
                                stream = payload.get("stream", "")
                                symbol = (
                                    stream.split("@")[0].upper()
                                    if "@" in stream
                                    else ""
                                )

                            if callback and symbol:
                                tick = self.parse_book_ticker(symbol, data)
                                if asyncio.iscoroutinefunction(callback):
                                    await callback(symbol, tick)
                                else:
                                    callback(symbol, tick)
                        except Exception:
                            logger.exception("Error processing WebSocket message")

            except asyncio.CancelledError:
                raise
            except ConnectionClosed:
                logger.info("WebSocket connection closed")
            except Exception as e:
                logger.error(f"WebSocket error: {e}")
            finally:
                if ws is not None:
                    self._active_ws.discard(ws)

            if self._stop.is_set():
                break

            logger.info(f"Reconnecting in {backoff:.1f}s...")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, max_backoff)

    def get_status(self) -> Dict[str, Any]:
        """Get current WebSocket client status."""
        return {
            "mode": self.config.mode,
            "sdk": self.config.sdk,
            "active_connections": len(self._active_ws),
        }

    async def __aenter__(self) -> "BinanceWebSocketClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()
