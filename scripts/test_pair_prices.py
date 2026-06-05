"""Fetch current prices for AEVOUSDT and SPXUSDT on testnet."""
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
        for symbol in ["AEVOUSDT", "SPXUSDT"]:
            ticker = await client.fetch_ticker(symbol)
            print(f"{symbol}: last_price={ticker.last_price}, "
                  f"high={ticker.high_price}, low={ticker.low_price}")
            info = await client.get_symbol_info(symbol)
            print(f"  qty_precision={info.quantity_precision}, "
                  f"price_precision={info.price_precision}, "
                  f"step={info.lot_size_filter.step_size}, "
                  f"min_qty={info.lot_size_filter.min_qty}")
            if info.notional_filter:
                print(f"  min_notional={info.notional_filter.min_notional}")
            else:
                print(f"  min_notional=None")
            print()
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
