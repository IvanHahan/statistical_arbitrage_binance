import asyncio
import os

from binance_common.configuration import ConfigurationRestAPI
from binance_sdk_derivatives_trading_usds_futures.derivatives_trading_usds_futures import (
    DerivativesTradingUsdsFutures,
)

base_url = "https://testnet.binancefuture.com"
binance_config = ConfigurationRestAPI(
    api_key=os.getenv("BINANCE_FUTURES_API_KEY"),
    api_secret=os.getenv("BINANCE_FUTURES_SECRET_KEY"),
    base_path=base_url,
)
client = DerivativesTradingUsdsFutures(
    config_rest_api=binance_config,
)

# FIX: Set the correct testnet WebSocket URL
# The SDK defaults to production wss://stream.binance.com:9443
# but testnet uses wss://stream.binancefuture.com
# if client._websocket_streams_config:
#     client._websocket_streams_config.stream_url = "wss://stream.binancefuture.com"
#     print(f"WebSocket URL set to: {client._websocket_streams_config.stream_url}")


async def create_connection_with_retry(max_retries=3, delay=1.0):
    """
    Create websocket connection with retry logic.

    The SDK's connect() method returns None when connection fails,
    AND it leaks the aiohttp session. We need to clean it up.
    """
    ws = client.websocket_streams

    for attempt in range(max_retries):
        print(f"Attempt {attempt + 1}/{max_retries}...")
        conn = await ws.create_connection()

        if conn is not None:
            print("✅ Connection successful")
            return conn

        # CRITICAL: Clean up the leaked session after failure
        # print(f"❌ Connection failed (returned None)")
        # if ws.session is not None:
        #     print(f"   Cleaning up leaked session...")
        #     try:
        #         await ws.session.close()
        #     except Exception as e:
        #         print(f"   Error closing leaked session: {e}")
        #     ws.session = None

        if attempt < max_retries - 1:
            print(f"   Retrying in {delay}s...")
            await asyncio.sleep(delay)

    raise ConnectionError(f"Failed to create connection after {max_retries} attempts")


async def main():
    # Create first connection with retry (more retries, longer delay for network issues)
    conn1 = await create_connection_with_retry(max_retries=5, delay=10.0)
    await conn1.close_connection(close_session=True)

    # Create second connection with retry
    conn2 = await create_connection_with_retry(max_retries=5, delay=10.0)
    await conn2.close_connection(close_session=True)
    print("✅ Both connections successful!")


if __name__ == "__main__":
    asyncio.run(main())
