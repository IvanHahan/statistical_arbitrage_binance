"""Test that second trade on same symbols skips leverage/margin calls."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

from src.execution.exchange import ExchangeExecutionEngine
from src.execution.base import ExecutionConfig
from src.infra.exchange.binance_client import BinanceClient, BinanceRestClientConfig
from src.domain import Signal, TradeLeg

BUDGET = 600.0
LEVERAGE = 3


async def main():
    config = BinanceRestClientConfig()
    client = BinanceClient(config)

    exec_config = ExecutionConfig(
        execution_mode="exchange",
        client_type="futures",
        order_timeout_seconds=30,
        max_retries=3,
        leverage_ratio=LEVERAGE,
        margin_mode="CROSSED",
        poll_interval_ms=500,
    )
    engine = ExchangeExecutionEngine(client=client, config=exec_config)

    try:
        for i in range(2):
            signal = Signal(
                id=f"test-signal-{i:03d}",
                strategy="pairs_strategy",
                signal_type="OPEN",
                legs=[
                    TradeLeg(symbol="AEVOUSDT", side="BUY", price=0.02037),
                    TradeLeg(symbol="SPXUSDT", side="SELL", ratio=0.071, price=0.2872),
                ],
                confidence=0.85,
                metadata={"reason": "TEST"},
            )

            for leg in signal.legs:
                leg_budget = BUDGET / len(signal.legs)
                if leg.quantity or leg.price:
                    quantity = leg.quantity or leg_budget / leg.price
                    leg.quantity = quantity
                else:
                    leg.quote_qty = leg_budget

            print(f"\n=== Trade {i+1} ===")
            result = await engine.execute(signal)
            print(f"success={result.success}, error={result.error}")

        print(f"\nLeverage cache: {engine._leverage_set_symbols}")
        print(f"Margin cache: {engine._margin_set_symbols}")

    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
