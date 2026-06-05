"""Close lingering test positions on testnet."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

from src.infra.exchange.binance_client import BinanceClient, BinanceRestClientConfig
from src.domain import Order


async def main():
    config = BinanceRestClientConfig()
    client = BinanceClient(config)
    try:
        for symbol in ["AEVOUSDT", "SPXUSDT"]:
            pos = await client.get_position_info(symbol)
            if pos and pos.position_amt != 0:
                side = "SELL" if pos.position_amt > 0 else "BUY"
                qty = abs(pos.position_amt)
                info = await client.get_symbol_info(symbol)
                step = info.lot_size_filter.step_size
                # Use small chunks; -4005 is an account-level max order qty
                max_chunk = 5000.0
                print(f"Closing {symbol}: {side} total={qty}, step={step}")

                remaining = qty
                while remaining > 0:
                    chunk = min(remaining, max_chunk)
                    chunk = (chunk // step) * step
                    if chunk <= 0:
                        break
                    print(f"  Placing {side} {chunk}")
                    order = await client.place_order(Order(
                        symbol=symbol,
                        side=side,
                        qty=chunk,
                        order_type="market",
                        market="futures",
                        client_order_id=f"cleanup_{symbol.lower()}_{remaining:.0f}",
                    ))
                    print(f"    Order {order.order_id} status={order.status}, filled={order.filled_qty}")
                    remaining -= chunk
            else:
                print(f"{symbol}: no position")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
