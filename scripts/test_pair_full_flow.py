"""Test full execution engine flow for pair strategy on testnet."""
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
        # Simulate a pair strategy signal
        signal = Signal(
            id="test-signal-001",
            strategy="pairs_strategy",
            signal_type="OPEN",
            legs=[
                TradeLeg(symbol="AEVOUSDT", side="BUY", price=0.02032),
                TradeLeg(symbol="SPXUSDT", side="SELL", ratio=0.071, price=0.2855),
            ],
            confidence=0.85,
            metadata={"reason": "TEST"},
        )
        
        # Apply trade manager logic
        for leg in signal.legs:
            leg_budget = BUDGET / len(signal.legs)
            if leg.quantity or leg.price:
                quantity = leg.quantity or leg_budget / leg.price
                leg.quantity = quantity
            else:
                leg.quote_qty = leg_budget
        
        print(f"Leg quantities before execution:")
        for i, leg in enumerate(signal.legs):
            print(f"  Leg {i}: {leg.symbol} qty={leg.quantity:.4f} side={leg.side}")
        
        print(f"\nCircuit breaker before: {client.circuit_breaker.state} (failures={client.circuit_breaker.failure_count})")
        
        result = await engine.execute(signal)
        
        print(f"\nCircuit breaker after: {client.circuit_breaker.state} (failures={client.circuit_breaker.failure_count})")
        print(f"Execution result: success={result.success}")
        if result.error:
            print(f"Error: {result.error}")
        for o in result.orders:
            print(f"  Order: {o.symbol} {o.side} filled={o.filled_qty} @ {o.avg_price}")
            
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
