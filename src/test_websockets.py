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


async def main():
    print("Creating connection 1...")
    conn1 = await client.websocket_streams.create_connection()
    print(f"conn1 = {conn1}")
    print(f"conn1 is None: {conn1 is None}")

    if conn1 is not None:
        await conn1.close_connection()

    print("\nCreating connection 2...")
    conn2 = await client.websocket_streams.create_connection()
    print(f"conn2 = {conn2}")
    print(f"conn2 is None: {conn2 is None}")

    if conn2 is not None:
        await conn2.close_connection()

    # The issue is in binance_common/websocket.py:
    # The connect() method returns 'self' on success, but returns None on exception
    # This causes alternating None returns when there are intermittent connection issues


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
