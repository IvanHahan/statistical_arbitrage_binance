"""Test placing realistic-sized orders for AEVOUSDT and SPXUSDT on testnet."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

from src.infra.exchange.binance_client import BinanceClient, BinanceClientError, BinanceRestClientConfig
from src.domain import Order

BUDGET_PER_LEG = 300.0
LEVERAGE = 3


async def test_order(client, symbol, price, budget):
    qty = budget / price
    print(f"\n=== {symbol} ===")
    print(f"Budget=${budget}, price=${price}, raw_qty={qty:.4f}")
    
    # Set leverage first
    try:
        await client.set_leverage(symbol, LEVERAGE)
        print(f"Leverage set to {LEVERAGE}x")
    except Exception as e:
        print(f"Leverage error: {e}")
    
    # Set margin type
    try:
        await client.set_margin_type(symbol, "CROSSED")
        print(f"Margin type set to CROSSED")
    except Exception as e:
        print(f"Margin type error: {e}")
    
    # Create order
    order = Order(
        symbol=symbol,
        side="BUY",
        qty=qty,
        order_type="market",
        market="futures",
        client_order_id=f"test_{symbol.lower()}",
    )
    
    # Try to place
    try:
        placed = await client.place_order(order)
        print(f"✅ Order placed: id={placed.order_id}, status={placed.status}, filled={placed.filled_qty}, avg_price={placed.avg_price}")
        
        # Rollback
        rollback = Order(
            symbol=symbol,
            side="SELL",
            qty=placed.filled_qty,
            order_type="market",
            market="futures",
            client_order_id=f"test_rb_{symbol.lower()}",
        )
        rb = await client.place_order(rollback)
        print(f"✅ Rollback: id={rb.order_id}, status={rb.status}, filled={rb.filled_qty}")
        return True
    except Exception as e:
        print(f"❌ Order failed: {e}")
        return False


async def main():
    config = BinanceRestClientConfig()
    client = BinanceClient(config)
    
    try:
        # Check circuit breaker state before
        status = client.get_status()
        print(f"Before: CB state={status['circuit_breaker_state']}")
        
        # Get prices
        aevo_ticker = await client.fetch_ticker("AEVOUSDT")
        spx_ticker = await client.fetch_ticker("SPXUSDT")
        
        aevo_ok = await test_order(client, "AEVOUSDT", aevo_ticker.last_price, BUDGET_PER_LEG)
        spx_ok = await test_order(client, "SPXUSDT", spx_ticker.last_price, BUDGET_PER_LEG)
        
        # Check circuit breaker state after
        status = client.get_status()
        print(f"\nAfter: CB state={status['circuit_breaker_state']}, failures={client.circuit_breaker.failure_count}")
        
        if aevo_ok and spx_ok:
            print("\n✅ Both orders succeeded")
        else:
            print("\n❌ Some orders failed")
            
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
