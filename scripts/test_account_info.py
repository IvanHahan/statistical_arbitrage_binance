"""Check what futures_account returns for leverage info."""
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
        # Use raw client to get full response
        raw = await client._request(
            "futures_account",
            lambda: client._get_client().futures_account(),
            weight=5,
        )
        positions = raw.get("positions", [])
        print(f"Total positions in account: {len(positions)}")
        
        for symbol in ["AEVOUSDT", "SPXUSDT", "BTCUSDT"]:
            pos = next((p for p in positions if p.get("symbol") == symbol), None)
            if pos:
                print(f"{symbol}: leverage={pos.get('leverage')}, margin_type={pos.get('margin_type')}, position_amt={pos.get('position_amt')}")
            else:
                print(f"{symbol}: NOT in positions array")
                
        # Show a few entries with zero position
        zero_positions = [p for p in positions if p.get("position_amt") == 0][:5]
        print(f"\nSample zero-position entries:")
        for p in zero_positions:
            print(f"  {p.get('symbol')}: leverage={p.get('leverage')}, margin_type={p.get('margin_type')}")
            
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
