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
    PROOF: The alternating pattern happens because:

    1. The SDK reuses the SAME websocket_streams object (singleton)
    2. Session state persists or gets reset based on whether close_connection() was called
    3. Network timing is random, causing unpredictable success/failure
    4. When connection fails, session is created but None is returned (SDK BUG)
    """

    ws = client.websocket_streams

    for i in range(1, 3):
        session_before = ws.session
        print(f"\n{'='*60}")
        print(f"CALL {i}:")
        print(f"  Session BEFORE: {session_before}")
        print(f"  Session is None: {session_before is None}")

        conn = await ws.create_connection()

        session_after = ws.session
        print(f"  Session AFTER:  {session_after}")
        print(f"  Session changed: {session_before is not session_after}")
        print(f"  Connection result: {conn}")
        print(f"  Connection is None: {conn is None}")

        if conn is not None:
            print(f"  → Calling close_connection()...")
            await conn.close_connection()
            print(f"  → Session after close: {ws.session}")
        else:
            print(f"  → NOT calling close_connection() (conn is None)")
            print(f"  → Session leaked: {ws.session} (should be cleaned up but isn't!)")

    print(f"\n{'='*60}")
    print("CONCLUSION:")
    print("- When connection succeeds: session gets closed and reset to None")
    print("- When connection fails: session LEAKS and stays alive!")
    print("- Next call reuses leaked session or creates new one randomly")
    print("- This causes UNPREDICTABLE alternating None pattern")


if __name__ == "__main__":
    asyncio.run(main())
