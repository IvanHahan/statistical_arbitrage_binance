"""Diagnosis script for KeyError during tick processing in PairsStrategy.

Reproduces the exact failure:
  Error processing tick for GUSDT: 'RVNUSDT'

Root cause: a pair exists in self._pairs but one of its symbols does not have
a PriceTracker in self.price_trackers. When on_tick() iterates pairs and calls
_has_sufficient_data(), it accesses self.price_trackers[symbol] for BOTH legs,
raising KeyError for the missing symbol.
"""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

from src.domain import TickData
from src.strategies.pair_strategy import PairsStrategy, PairsStrategyConfig
from src.strategies.price_tracker import PriceTrackerConfig


async def main():
    config = PairsStrategyConfig(
        pair_source={"type": "discovered"},
        price_tracker=PriceTrackerConfig(lookback_period=10, tick_accumulation_sec=1.0),
    )
    mock_pm = MagicMock()
    mock_pm.get_active_positions = AsyncMock(return_value=[])

    strategy = PairsStrategy(config=config, position_manager=mock_pm)

    # Simulate the real-world drift: pair exists but RVNUSDT has no PriceTracker.
    # This happens when _load_pairs() or update_pairs() adds a pair whose symbols
    # haven't been registered by on_symbols_added() yet (or were removed).
    strategy._add_pair(("GUSDT", "RVNUSDT"))

    # Register ONLY GUSDT (as would happen if RVNUSDT never entered the canonical set)
    strategy._register_symbol("GUSDT")

    print(f"Pairs tracked: {strategy.pairs}")
    print(f"Price trackers: {list(strategy.price_trackers.keys())}")
    print(f"Has GUSDT tracker? {'GUSDT' in strategy.price_trackers}")
    print(f"Has RVNUSDT tracker? {'RVNUSDT' in strategy.price_trackers}")
    print()

    # Feed enough ticks to GUSDT so it alone would have "sufficient data"
    base_ts = int(datetime.now(timezone.utc).timestamp() * 1000)
    for i in range(15):
        tick = TickData(
            symbol="GUSDT",
            price=1.0 + i * 0.01,
            volume=100.0,
            timestamp=base_ts + i * 1000,
            bid=1.0 + i * 0.01,
            ask=1.0 + i * 0.01 + 0.001,
            bid_volume=50.0,
            ask_volume=50.0,
        )
        try:
            await strategy.on_tick(tick)
        except Exception as e:
            print(f"[FAIL] Tick {i+1} for GUSDT raised {type(e).__name__}: {e}")
            break
    else:
        print("[SUCCESS] Ticks processed without KeyError — fix is working.")
        return

    print()
    print("=" * 60)
    print("DIAGNOSIS SUMMARY")
    print("=" * 60)
    print("""
The pair (GUSDT, RVNUSDT) exists in strategy._pairs,
but RVNUSDT is missing from strategy.price_trackers.

In on_tick(), when processing a GUSDT tick, the code does:

    for pair in self.pairs:
        if tick.symbol in pair:               # True for (GUSDT, RVNUSDT)
            if self._has_sufficient_data(pair):
                ...
            else:
                # Log message accesses price_trackers for BOTH symbols
                len(self.price_trackers[pair[1]].candles)   # KeyError here!

FIX APPLIED:
1. _has_sufficient_data() now uses .get(symbol) and returns False if missing.
2. The insufficient_data log in on_tick() now uses .get() with safe fallbacks.
""")


if __name__ == "__main__":
    asyncio.run(main())
