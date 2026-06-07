"""Run pair discovery engine using config/simulation.yaml settings."""

import asyncio
import os
import sys

from dotenv import load_dotenv

# Load .env before importing project modules
load_dotenv(".env")

# Add src to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import yaml

from src.infra.exchange.binance_client import BinanceClient, BinanceRestClientConfig
from src.pair_discovery.engine import get_top_symbols_by_volume, PairDiscoveryEngine
from src.pair_discovery.models import DiscoveryConfig


async def main():
    # Load simulation.yaml
    config_path = os.path.join(os.path.dirname(__file__), "..", "config", "simulation.yaml")
    with open(config_path, "r") as f:
        sim_config = yaml.safe_load(f)

    discovery_cfg = sim_config.get("discovery_engine", {})

    # Build DiscoveryConfig from YAML
    discovery_config = DiscoveryConfig(
        min_correlation=discovery_cfg.get("min_correlation", 0.5),
        max_adf_pvalue=discovery_cfg.get("max_adf_pvalue", 0.05),
        min_half_life_hours=discovery_cfg.get("min_half_life_hours", 2.0),
        max_half_life_hours=discovery_cfg.get("max_half_life_hours", 30.0),
        expiry_factor=discovery_cfg.get("expiry_factor", 0.3),
        max_pairs=discovery_cfg.get("max_pairs", 30),
        timeframe=discovery_cfg.get("timeframe", "1h"),
        batch_size=discovery_cfg.get("batch_size", 1000),
        semaphore_limit=discovery_cfg.get("semaphore_limit", 5),
        universe_top_k=discovery_cfg.get("universe_top_k", 100),
    )

    # Binance client config (testnet from YAML)
    binance_cfg = sim_config.get("binance", {})
    testnet = binance_cfg.get("testnet", True)

    rest_config = BinanceRestClientConfig(testnet=testnet)
    client = BinanceClient(rest_config)

    print(f"Mode: {'testnet' if rest_config.testnet else 'LIVE'}")
    print(f"Fetching top {discovery_config.universe_top_k} symbols by volume...")

    top_symbols = await get_top_symbols_by_volume(client, k=discovery_config.universe_top_k)
    print(f"Got {len(top_symbols)} symbols: {top_symbols[:10]}...")

    if len(top_symbols) < 2:
        print("ERROR: Need at least 2 symbols!")
        await client.close()
        return

    engine = PairDiscoveryEngine(client, discovery_config)

    lookback_days = sim_config.get("strategies", {}).get("pairs_strategy", {}).get("pair_source", {}).get("lookback_days", 30)

    print(f"\nRunning discovery with {len(top_symbols)} symbols, lookback={lookback_days}d, timeframe={discovery_config.timeframe}")
    print(f"Filters: corr>={discovery_config.min_correlation}, adf_p<={discovery_config.max_adf_pvalue}, "
          f"hl in [{discovery_config.min_half_life_hours}, {discovery_config.max_half_life_hours}]h")

    results = await engine.discover(universe=top_symbols, lookback_days=lookback_days)

    print(f"\n=== RESULTS: {len(results)} pairs discovered (capped by discovery_engine.max_pairs={discovery_config.max_pairs}) ===")
    for i, dp in enumerate(results):
        print(f"  {i+1}. {dp.pair[0]}/{dp.pair[1]} | "
              f"corr={dp.correlation:.3f} | adf_p={dp.adf_pvalue:.4f} | "
              f"hl={dp.half_life_hours:.1f}h | z={dp.current_zscore:.2f} | "
              f"hedge={dp.hedge_ratio:.4f} | score={dp.score:.4f}")

    await client.close()


if __name__ == "__main__":
    asyncio.run(main())
