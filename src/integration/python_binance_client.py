"""
Binance Client wrapper for managing API connections.
"""

import os
import time
from typing import Any, Dict, Optional

from binance.client import Client
from binance.exceptions import BinanceAPIException, BinanceRequestException
from loguru import logger


class BinanceClient:
    """Wrapper class for Binance API client."""

    _instance = None  # Singleton pattern
    _exchange_info_cache = None  # Cache for exchange info
    _rate_limit_counter = 0  # Track API requests
    _rate_limit_reset_time = time.time()  # Track when to reset counter

    def __new__(
        cls,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        testnet: bool = True,
    ):
        """
        Implement singleton pattern.

        Returns:
            BinanceClient: Singleton instance
        """
        if cls._instance is None:
            cls._instance = super(BinanceClient, cls).__new__(cls)
        return cls._instance

    def __init__(
        self,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        testnet: bool = True,
    ):
        """
        Initialize Binance client.

        Args:
            api_key: Binance API key (optional, defaults to config)
            api_secret: Binance API secret (optional, defaults to config)
        """
        # Skip re-initialization if singleton already initialized
        if hasattr(self, "client"):
            logger.debug("Reusing existing BinanceClient singleton instance")
            return

        self.api_key = api_key
        self.api_secret = api_secret

        if not self.api_key or not self.api_secret:
            raise ValueError("API key and secret are required")

        # Initialize client
        # Note: python-binance handles testnet automatically when testnet=True
        self.client = Client(
            api_key=self.api_key, api_secret=self.api_secret, testnet=testnet
        )

        logger.info(f"Binance client initialized (testnet: {testnet})")

    def test_connection(self) -> bool:
        """
        Test connection to Binance API.

        Returns:
            bool: True if connection is successful
        """
        try:
            self.client.ping()
            logger.info("Successfully connected to Binance API")
            return True
        except (BinanceAPIException, BinanceRequestException) as e:
            logger.error(f"Failed to connect to Binance API: {e}")
            return False

    def _increment_rate_limit(self, weight: int = 1) -> None:
        """
        Track API request count for rate limiting.

        Binance allows 1200 requests per minute. Warn if approaching limit.
        Counter resets every 60 seconds to align with Binance's rate limit window.

        Args:
            weight: Request weight (different endpoints have different weights)
        """
        current_time = time.time()

        # Reset counter if 60 seconds have passed
        if current_time - BinanceClient._rate_limit_reset_time >= 60:
            logger.debug(
                f"Resetting rate limit counter (was {BinanceClient._rate_limit_counter})"
            )
            BinanceClient._rate_limit_counter = 0
            BinanceClient._rate_limit_reset_time = current_time

        BinanceClient._rate_limit_counter += weight
        if BinanceClient._rate_limit_counter > 1000:
            logger.warning(
                f"Approaching API rate limit: {BinanceClient._rate_limit_counter}/1200 requests"
            )
        logger.debug(f"API requests made: {BinanceClient._rate_limit_counter}/1200")

    def get_rate_limit_status(self) -> Dict[str, int]:
        """
        Get current rate limit status.

        Returns:
            dict: Rate limit counter and limit information
        """
        return {
            "requests_made": BinanceClient._rate_limit_counter,
            "rate_limit": 1200,
            "remaining": max(0, 1200 - BinanceClient._rate_limit_counter),
        }

    def get_account_info(self) -> Dict[str, Any]:
        """
        Get account information.

        Returns:
            dict: Account information including balances
        """
        try:
            self._increment_rate_limit(weight=10)
            account = self.client.get_account()
            logger.info("Retrieved account information")
            return account
        except (BinanceAPIException, BinanceRequestException) as e:
            logger.error(f"Failed to get account info: {e}")
            raise

    def get_balance(self, asset: str = "USDT") -> Dict[str, str]:
        """
        Get balance for a specific asset.

        Args:
            asset: Asset symbol (e.g., 'USDT', 'BTC')

        Returns:
            dict: Balance information with 'free' and 'locked' amounts
        """
        try:
            self._increment_rate_limit(weight=1)
            balance = self.client.get_asset_balance(asset=asset)
            logger.info(f"Balance for {asset}: {balance}")
            return balance
        except (BinanceAPIException, BinanceRequestException) as e:
            logger.error(f"Failed to get balance for {asset}: {e}")
            raise

    def get_symbol_info(self, symbol: str) -> Dict[str, Any]:
        """
        Get information about a trading symbol (cached).

        Uses cached exchange info to minimize API calls. Exchange metadata
        doesn't change frequently, so caching improves performance.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')

        Returns:
            dict: Symbol information including filters and trading rules
        """
        try:
            # Load cache if not already loaded
            if BinanceClient._exchange_info_cache is None:
                exchange_info = self.client.get_exchange_info()
                BinanceClient._exchange_info_cache = exchange_info
                logger.info("Cached exchange info from Binance API")
            else:
                exchange_info = BinanceClient._exchange_info_cache

            for s in exchange_info["symbols"]:
                if s["symbol"] == symbol:
                    logger.info(f"Retrieved info for {symbol} (from cache)")
                    return s
            raise ValueError(f"Symbol {symbol} not found")
        except (BinanceAPIException, BinanceRequestException) as e:
            logger.error(f"Failed to get symbol info for {symbol}: {e}")
            raise

    def get_order_book(self, symbol: str, limit: int = 20) -> Dict[str, Any]:
        """
        Get order book (asks and bids) for a symbol.

        Used for market liquidity validation before executing trades.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')
            limit: Number of levels to fetch (default 20, can be up to 5000)

        Returns:
            dict: Order book with 'asks' and 'bids' arrays
                  Each entry: [price (str), quantity (str)]

        Example:
            {
                'asks': [['100.0', '1.5'], ['100.1', '2.0']],  # sell orders
                'bids': [['99.9', '1.0'], ['99.8', '3.0']],    # buy orders
                'lastUpdateId': 123456
            }
        """
        try:
            self._increment_rate_limit(weight=1)
            order_book = self.client.get_order_book(symbol=symbol, limit=limit)
            logger.debug(f"Retrieved order book for {symbol} (limit={limit})")
            return order_book
        except (BinanceAPIException, BinanceRequestException) as e:
            logger.error(f"Failed to get order book for {symbol}: {e}")
            raise

    def get_ticker_price(self, symbol: str, buy: bool = True) -> float:
        """
        Get current price for a symbol.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')
            buy: Deprecated parameter, kept for backward compatibility

        Returns:
            float: Current price (for backward compatibility)
        """
        price_dict = self.get_ticker_prices(symbol=symbol)
        if price_dict is None:
            return None
        return price_dict["bid"] if not buy else price_dict["ask"]

    def get_ticker_prices(self, symbol: str) -> Optional[Dict[str, float]]:
        """
        Get both bid and ask prices for a symbol.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')

        Returns:
            dict: Dictionary with 'bid' and 'ask' keys, or None if unavailable
                  Example: {'bid': 40249.5, 'ask': 40250.5}
        """
        try:
            self._increment_rate_limit(weight=1)
            order_book = self.client.get_order_book(symbol=symbol, limit=1)
            if order_book and "asks" in order_book and "bids" in order_book:
                if order_book["asks"] and order_book["bids"]:
                    return {
                        "bid": float(order_book["bids"][0][0]),  # Top bid price
                        "ask": float(order_book["asks"][0][0]),  # Top ask price
                    }
            return None
        except (BinanceAPIException, BinanceRequestException) as e:
            logger.error(f"Failed to get ticker prices for {symbol}: {e}")
            raise

    def get_historical_prices(
        self, symbol: str, interval: str = "1m", limit: int = 100
    ) -> list[float]:
        """
        Get historical prices (closing prices) from klines.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')
            interval: Kline interval (e.g., '1m', '5m', '15m', '1h')
            limit: Number of klines to fetch (max 1000)

        Returns:
            list: List of closing prices in chronological order
        """
        try:
            self._increment_rate_limit(weight=1)
            klines = self.client.get_klines(
                symbol=symbol, interval=interval, limit=limit
            )
            # Extract closing prices (index 4 in each kline)
            prices = [float(kline[4]) for kline in klines]
            logger.info(
                f"Retrieved {len(prices)} historical prices for {symbol} ({interval})"
            )
            return prices
        except (BinanceAPIException, BinanceRequestException) as e:
            logger.error(f"Failed to get historical prices for {symbol}: {e}")
            raise

    def get_24h_ticker(self, symbol: str) -> Dict[str, Any]:
        """
        Get 24-hour ticker statistics for a symbol.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')

        Returns:
            dict: 24h ticker data including high, low, volume, price change, etc.
        """
        try:
            self._increment_rate_limit(weight=1)
            ticker = self.client.get_ticker(symbol=symbol)
            logger.info(f"Retrieved 24h ticker for {symbol}")
            return ticker
        except (BinanceAPIException, BinanceRequestException) as e:
            logger.error(f"Failed to get 24h ticker for {symbol}: {e}")
            raise

    def get_trade_history(self, symbol: str, limit: int = 100) -> list:
        """
        Get recent trade history for a symbol.

        Used for entry price recovery in DipTradingBot. Returns actual executed
        trades with precise entry prices.

        Args:
            symbol: Trading pair symbol (e.g., 'BTCUSDT')
            limit: Number of trades to retrieve (max 1000, default 100)

        Returns:
            list: List of trade records with timestamps, prices, and quantities
        """
        try:
            self._increment_rate_limit(weight=10)
            trades = self.client.get_my_trades(symbol=symbol, limit=limit)
            logger.info(f"Retrieved {len(trades)} recent trades for {symbol}")
            return trades
        except (BinanceAPIException, BinanceRequestException) as e:
            logger.error(f"Failed to get trade history for {symbol}: {e}")
            raise

    def get_all_trading_pairs(self) -> list[Dict[str, Any]]:
        """
        Get all available trading pairs from Binance.

        Uses cached exchange info to minimize API calls.

        Returns:
            list: List of all trading pair information
        """
        try:
            # Load cache if not already loaded
            if BinanceClient._exchange_info_cache is None:
                self._increment_rate_limit(weight=10)
                exchange_info = self.client.get_exchange_info()
                BinanceClient._exchange_info_cache = exchange_info
                logger.info("Cached exchange info from Binance API")
            else:
                exchange_info = BinanceClient._exchange_info_cache

            symbols = exchange_info.get("symbols", [])
            logger.info(f"Retrieved {len(symbols)} trading pairs from exchange")
            return symbols
        except (BinanceAPIException, BinanceRequestException) as e:
            logger.error(f"Failed to get trading pairs: {e}")
            raise

    def get_unique_assets(
        self, quote_assets: Optional[list[str]] = None, min_volume_usdt: float = 0
    ) -> set[str]:
        """
        Extract unique base and quote assets from all trading pairs.

        Args:
            quote_assets: Filter pairs by quote assets (e.g., ['USDT', 'BTC', 'ETH'])
                         If None, includes all pairs
            min_volume_usdt: Minimum 24h volume in USDT to include asset (default 0)

        Returns:
            set: Set of unique asset symbols found in trading pairs
        """
        try:
            all_pairs = self.get_all_trading_pairs()
            unique_assets = set()

            for pair_info in all_pairs:
                symbol = pair_info.get("symbol", "")
                base_asset = pair_info.get("baseAsset", "")
                quote_asset = pair_info.get("quoteAsset", "")
                status = pair_info.get("status", "")

                # Only include TRADING pairs
                if status != "TRADING":
                    continue

                # Filter by quote assets if specified
                if quote_assets and quote_asset not in quote_assets:
                    continue

                # Add both base and quote assets
                if base_asset:
                    unique_assets.add(base_asset)
                if quote_asset:
                    unique_assets.add(quote_asset)

            logger.info(
                f"Extracted {len(unique_assets)} unique assets from {len(all_pairs)} trading pairs"
            )
            return unique_assets
        except Exception as e:
            logger.error(f"Failed to extract unique assets: {e}")
            raise

    def get_client(self) -> Client:
        """
        Get the underlying Binance client instance.

        Returns:
            Client: Binance client instance
        """
        return self.client


if __name__ == "__main__":
    # Example usage
    binance_client = BinanceClient(
        os.environ.get("BINANCE_API_KEY"), os.environ.get("BINANCE_SECRET_KEY"), True
    )
    connected = binance_client.test_connection()
    if connected:
        account_info = binance_client.get_account_info()
        print(account_info)
