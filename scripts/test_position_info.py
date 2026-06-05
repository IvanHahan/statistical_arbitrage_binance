"""Check what get_position_info returns for symbols with/without positions."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

from src.infra.exchange.binance_client import BinanceClient, BinanceRestClientConfig


async def main():
    config = BinanceRestClientConfig()
    client = BinanceClient(config)
    try:
        for symbol in ["AEVOUSDT", "SPXUSDT", "BTCUSDT", "NEVERTRADEDUSDT"]:
            try:
                pos = await client.get_position_info(symbol)
                if pos:
                    print(f"{symbol}: leverage={pos.leverage}, margin_type={pos.margin_type}, "
                          f"position_amt={pos.position_amt}")
                else:
                    print(f"{symbol}: None (no position info)")
            except Exception as e:
                print(f"{symbol}: ERROR - {e}")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
