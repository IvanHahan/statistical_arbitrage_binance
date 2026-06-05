"""Test script to reproduce pair strategy circuit breaker issue on testnet.

Tests:
1. Connection to Binance Futures testnet
2. Symbol availability for AEVOUSDT and SPXUSDT
3. Leverage setting
4. Order placement (tiny market order)
"""
import asyncio
import os
import sys
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

from src.infra.exchange.binance_client import (
    BinanceClient,
    BinanceClientError,
    BinanceRestClientConfig,
)
from src.utils.logging import logger

# Symbols from the user's error report
TEST_SYMBOLS = ["AEVOUSDT", "SPXUSDT"]


async def test_connection(client: BinanceClient) -> bool:
    """Test basic connectivity."""
    print("\n=== 1. Testing Connection ===")
    try:
        balance = await client.account_balance()
        usdt = next((b for b in balance if b.asset == "USDT"), None)
        if usdt:
            print(f"  ✅ Connected. USDT balance: {usdt.balance}")
        else:
            print(f"  ✅ Connected. Balances: {[b.asset for b in balance[:5]]}")
        return True
    except Exception as e:
        print(f"  ❌ Connection failed: {e}")
        return False


async def test_symbol_info(client: BinanceClient, symbol: str) -> bool:
    """Test if symbol exists and get its trading rules."""
    print(f"\n=== 2. Testing Symbol: {symbol} ===")
    try:
        info = await client.get_symbol_info(symbol)
        print(f"  ✅ Symbol found")
        print(f"     - Quantity precision: {info.quantity_precision}")
        print(f"     - Price precision: {info.price_precision}")
        print(f"     - Lot size: min={info.lot_size_filter.min_qty}, "
              f"max={info.lot_size_filter.max_qty}, step={info.lot_size_filter.step_size}")
        if info.notional_filter:
            print(f"     - Min notional: {info.notional_filter.min_notional}")
        else:
            print(f"     - Min notional: not set")
        return True
    except BinanceClientError as e:
        error_str = str(e).lower()
        if "not found" in error_str or "-1121" in error_str:
            print(f"  ❌ Symbol NOT AVAILABLE on testnet: {e}")
        else:
            print(f"  ❌ Error fetching symbol info: {e}")
        return False
    except Exception as e:
        print(f"  ❌ Unexpected error: {e}")
        return False


async def test_leverage(client: BinanceClient, symbol: str) -> bool:
    """Test setting leverage."""
    print(f"\n=== 3. Testing Leverage for {symbol} ===")
    try:
        result = await client.set_leverage(symbol, leverage=3)
        print(f"  ✅ Leverage set to {result.leverage}x")
        return True
    except Exception as e:
        print(f"  ❌ Failed to set leverage: {e}")
        return False


async def test_place_tiny_order(client: BinanceClient, symbol: str) -> bool:
    """Test placing a tiny market order (will be rolled back)."""
    print(f"\n=== 4. Testing Order Placement for {symbol} ===")
    from src.domain import Order
    try:
        # Get symbol info to determine minimum qty
        info = await client.get_symbol_info(symbol)
        min_qty = info.lot_size_filter.min_qty
        step = info.lot_size_filter.step_size

        # Use minimum allowed quantity
        qty = max(min_qty, step)

        order = Order(
            symbol=symbol,
            side="BUY",
            qty=qty,
            order_type="market",
            market="futures",
            client_order_id=f"test_{symbol.lower()}",
        )
        placed = await client.place_order(order)
        print(f"  ✅ Order placed: id={placed.order_id}, status={placed.status}, "
              f"filled={placed.filled_qty}, avg_price={placed.avg_price}")

        # Rollback: sell it back
        print(f"  🔄 Rolling back (selling {placed.filled_qty})...")
        rollback = Order(
            symbol=symbol,
            side="SELL",
            qty=placed.filled_qty,
            order_type="market",
            market="futures",
            client_order_id=f"test_rollback_{symbol.lower()}",
        )
        rollback_placed = await client.place_order(rollback)
        print(f"  ✅ Rollback order: id={rollback_placed.order_id}, "
              f"status={rollback_placed.status}, filled={rollback_placed.filled_qty}")
        return True
    except Exception as e:
        print(f"  ❌ Order placement failed: {e}")
        return False


async def test_circuit_breaker_state(client: BinanceClient):
    """Print circuit breaker and rate limiter status."""
    print("\n=== Client Status ===")
    status = client.get_status()
    print(f"  Testnet: {status['testnet']}")
    print(f"  Circuit breaker state: {status['circuit_breaker_state']}")
    print(f"  Rate limit usage: {status['rate_limit_usage']:.1f}%")


async def main():
    config = BinanceRestClientConfig()
    print(f"API Key present: {bool(config.api_key)}")
    print(f"API Secret present: {bool(config.api_secret)}")
    print(f"Testnet mode: {config.testnet}")

    if not config.api_key or not config.api_secret:
        print("\n❌ MISSING API CREDENTIALS")
        print("Expected env vars (with env_prefix='binance_'):")
        print("  - binance_testnet_api_key")
        print("  - binance_testnet_api_secret")
        print("\nOr for live:")
        print("  - binance_live_api_key")
        print("  - binance_live_api_secret")
        sys.exit(1)

    client = BinanceClient(config=config)

    try:
        await test_circuit_breaker_state(client)

        connected = await test_connection(client)
        if not connected:
            print("\n❌ Cannot proceed without connection")
            return

        for symbol in TEST_SYMBOLS:
            symbol_ok = await test_symbol_info(client, symbol)
            if not symbol_ok:
                print(f"\n⚠️ Skipping remaining tests for {symbol}")
                continue

            lev_ok = await test_leverage(client, symbol)
            if not lev_ok:
                print(f"\n⚠️ Skipping order test for {symbol}")
                continue

            await test_place_tiny_order(client, symbol)

        print("\n=== Final Status ===")
        await test_circuit_breaker_state(client)

    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
