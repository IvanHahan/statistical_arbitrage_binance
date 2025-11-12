"""Test script for BinanceWebSocketClient using python-binance.

This script demonstrates the usage of the Futures WebSocket client with the watch_ticker method.
"""

import asyncio
import os

from dotenv import load_dotenv

from src.infra.exchange.binance_ws_client_unoff import BinanceWebSocketClient
from src.utils.logging import logger

# Load environment variables
load_dotenv()


async def ticker_callback(symbol: str, data: dict):
    """Callback to handle futures ticker updates.

    Args:
        symbol: The symbol that was updated
        data: The futures ticker data
    """
    logger.info(f"Futures Ticker update for {symbol}:")
    logger.info(f"  Best Bid: {data.get('b', 'N/A')} @ {data.get('B', 'N/A')}")
    logger.info(f"  Best Ask: {data.get('a', 'N/A')} @ {data.get('A', 'N/A')}")
    logger.info(f"  Update ID: {data.get('u', 'N/A')}")


async def main():
    """Main function to test the WebSocket client."""
    # Get API credentials from environment
    api_key = os.getenv("BINANCE_API_KEY", "")
    secret_key = os.getenv("BINANCE_SECRET_KEY", "")
    testnet = os.getenv("BINANCE_TESTNET", "true").lower() == "true"

    if not api_key or not secret_key:
        logger.error("API credentials not found in environment variables")
        logger.info("Please set BINANCE_API_KEY and BINANCE_SECRET_KEY")
        return

    logger.info("Initializing BinanceWebSocketClient for Futures...")

    # Create client using context manager
    async with BinanceWebSocketClient(
        api_key=api_key,
        secret_key=secret_key,
        testnet=testnet,
    ) as client:
        # Check status
        status = client.get_status()
        logger.info(f"Client status: {status}")

        # Watch multiple futures symbols
        symbols = ["BTCUSDT", "ETHUSDT"]
        logger.info(f"Starting to watch futures tickers for: {symbols}")

        try:
            # This will run indefinitely until interrupted
            await client.watch_ticker(symbols, callback=ticker_callback)
        except KeyboardInterrupt:
            logger.info("Interrupted by user")
        except Exception as e:
            logger.error(f"Error during ticker watch: {e}", exc_info=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Script terminated by user")
