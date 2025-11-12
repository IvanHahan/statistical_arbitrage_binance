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


async def main():
    """
    THE MYSTERY EXPLAINED:

    The SDK has a race condition/state issue. Here's what happens:

    1. client.websocket_streams is a SINGLE SHARED INSTANCE (singleton pattern)
    2. It has a 'self.session' attribute that persists across calls
    3. The connect() method does: if self.session is None: self.session = aiohttp.ClientSession()

    SCENARIO A (conn1 succeeds, conn2 fails):
    - Call 1: self.session is None → creates session → tries to connect
      - If connect succeeds: returns self ✅
      - If connect fails: session was already created, exception raised, returns None ❌
    - Call 2: self.session is NOT None (still exists from call 1!)
      - Tries to connect with existing session
      - If fails: returns None ❌

    SCENARIO B (conn1 fails, conn2 succeeds):
    - Call 1: self.session is None → creates session → connect fails → returns None ❌
    - Call 2: self.session is NOT None → tries with existing session → might succeed ✅

    The pattern alternates because:
    - Session creation is separate from connection success
    - Once session is created, it persists across calls
    - Network timing varies (DNS, timeouts, etc.)
    """

    ws = client.websocket_streams
    print(f"WebSocket streams object: {ws}")
    print(f"Session before call 1: {ws.session}")

    print("\n=== Creating connection 1 ===")
    conn1 = await ws.create_connection()
    print(f"conn1 = {conn1}")
    print(f"Session after call 1: {ws.session}")
    print(f"Session is same object: {ws.session is client.websocket_streams.session}")

    if conn1 is not None:
        await conn1.close_connection()

    print("\n=== Creating connection 2 ===")
    print(f"Session before call 2: {ws.session}")
    conn2 = await ws.create_connection()
    print(f"conn2 = {conn2}")
    print(f"Session after call 2: {ws.session}")

    if conn2 is not None:
        await conn2.close_connection()


if __name__ == "__main__":
    asyncio.run(main())
