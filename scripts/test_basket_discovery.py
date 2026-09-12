#!/usr/bin/env python3
"""Test basket discovery across sizes (k=3/5/7/10) on testnet.

Usage:
    python scripts/test_basket_discovery.py

Requires ``BINANCE_API_KEY`` / ``BINANCE_API_SECRET`` / ``BINANCE_MODE=testnet``
in ``.env`` (or env vars).
"""

import asyncio
import os
import sys
import time
from math import comb

from dotenv import load_dotenv

for _env in (".env.binance-live", ".env.live", ".env"):
    load_dotenv(_env)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.basket_discovery import BasketDiscoveryConfig, BasketDiscoveryEngine
from src.infra.exchange.binance_client import BinanceClient, BinanceRestClientConfig
from src.pair_discovery.engine import get_top_symbols_by_volume


async def main():
    client_config = BinanceRestClientConfig()
    client = BinanceClient(client_config)

    print(f"Binance mode: {client_config.mode}")
    print("Fetching top-100 symbols by volume...")
    top100 = await get_top_symbols_by_volume(client, k=100)
    print(f"Got {len(top100)} symbols: {', '.join(top100[:10])} ...\n")

    sizes = [
        (3, "k=3"),
        (5, "k=5"),
        (7, "k=7"),
        (10, "k=10"),
    ]

    for basket_size, label in sizes:
        universe = top100
        print("=" * 66)
        print(f"BASKET SIZE = {label}  |  universe = top100  (greedy, seeds={config.greedy_seed_pairs})")
        print(f"  Full enumeration would be: C(100,{basket_size}) ≈ {comb(100, basket_size):_}")
        print(f"  Greedy: ~{config.greedy_seed_pairs} seeds × {basket_size-1} steps × 100 candidates ≈ {config.greedy_seed_pairs * (basket_size-1) * 100:_} Johansen tests")

        config = BasketDiscoveryConfig(
            basket_size=basket_size,
            min_correlation=0.5,
            max_trace_pvalue=0.05,
            min_half_life_hours=2.0,
            max_half_life_hours=30.0,
            max_baskets=10,
            timeframe="1h",
            lookback_days=30,
        )

        t0 = time.monotonic()
        try:
            results = await BasketDiscoveryEngine(client, config).discover(
                universe=universe,
                lookback_days=30,
            )
        except Exception as e:
            print(f"  ERROR: {e}")
            continue

        elapsed = time.monotonic() - t0
        print(f"  Found {len(results)} baskets in {elapsed:.0f}s")

        if results:
            for b in results:
                assets = " / ".join(b.assets)
                print(
                    f"    {assets:35s}  "
                    f"corr={b.correlation:.3f}  "
                    f"hl={b.half_life_hours:.1f}h  "
                    f"trace_p={b.trace_pvalue:.4f}  "
                    f"score={b.score:.4f}"
                )
        else:
            print("  (no baskets passed all filters)")
        print()

    await client.close()


if __name__ == "__main__":
    asyncio.run(main())
