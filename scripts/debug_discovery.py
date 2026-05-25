"""Debug script: run pair discovery against real Binance and report what happens."""

import asyncio
import os
import sys

from dotenv import load_dotenv

# Load .env before importing project modules
load_dotenv(".env")

# Add src to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.infra.exchange.binance_client import BinanceClient, BinanceRestClientConfig
from src.pair_discovery.engine import get_top_symbols_by_volume, PairDiscoveryEngine
from src.pair_discovery.models import DiscoveryConfig


async def main():
    config = BinanceRestClientConfig()
    client = BinanceClient(config)

    discovery_config = DiscoveryConfig(universe_top_k=100)

    print(f"Mode: {'testnet' if config.testnet else 'LIVE'}")
    print(f"Fetching top {discovery_config.universe_top_k} symbols by volume...")

    top_symbols = await get_top_symbols_by_volume(client, k=discovery_config.universe_top_k)
    print(f"Got {len(top_symbols)} symbols: {top_symbols[:10]}...")

    if len(top_symbols) < 2:
        print("ERROR: Need at least 2 symbols!")
        return

    engine = PairDiscoveryEngine(client, discovery_config)

    print(f"\nRunning discovery with {len(top_symbols)} symbols, lookback=30d, timeframe=1h")
    print(f"Filters: corr>={discovery_config.min_correlation}, adf_p<={discovery_config.max_adf_pvalue}, "
          f"hl in [{discovery_config.min_half_life_hours}, {discovery_config.max_half_life_hours}]h")

    results = await engine.discover(universe=top_symbols, lookback_days=30)

    print(f"\n=== RESULTS: {len(results)} pairs passed all filters ===")
    for i, dp in enumerate(results[:10]):
        print(f"  {i+1}. {dp.pair[0]}/{dp.pair[1]} | "
              f"corr={dp.correlation:.3f} | adf_p={dp.adf_pvalue:.4f} | "
              f"hl={dp.half_life_hours:.1f}h | z={dp.current_zscore:.2f} | "
              f"hedge={dp.hedge_ratio:.4f} | score={dp.score:.4f}")

    await client.close()


if __name__ == "__main__":
    asyncio.run(main())
