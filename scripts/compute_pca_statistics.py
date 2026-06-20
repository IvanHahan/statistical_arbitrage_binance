#!/usr/bin/env python3
"""Offline PCA statistics computation script.

Fetches historical OHLCV data for a basket of assets and computes:
- Covariance matrix and eigendecomposition (eigenvectors, eigenvalues)
- Historical z-score distributions (mean, std per principal component)
- Correlation matrix
- Variance explained ratio

Output: JSON file with pre-computed statistics for use by live trading bot.

Usage (with explicit assets):
    python scripts/compute_pca_statistics.py \
        --assets BTCUSDT,ETHUSDT,BNBUSDT \
        --lookback-hours 4320 \
        --timeframe 1h \
        --output config/pca_stats.json

Usage (with top-K assets by volume):
    python scripts/compute_pca_statistics.py \
        --top-k 10 \
        --quote-asset USDT \
        --lookback-hours 4320 \
        --timeframe 1h
"""

import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from src.domain import (
    PCABasketStatistics,
    PCAComponentStats,
    PCAStatisticsMetadata,
    ResidualStats,
    ZScoreStats,
)
from src.infra.exchange import BinanceClient
from src.utils.config import Settings
from src.utils.logging import configure_logging, logger


class PCAStatisticsComputer:
    """Computes and stores PCA statistics from historical market data."""

    def __init__(
        self,
        client: BinanceClient,
        assets: List[str],
        lookback_hours: int = 4320,
        timeframe: str = "1h",
    ):
        """Initialize PCA statistics computer.

        Args:
            client: Initialized BinanceClient for data fetching
            assets: List of asset symbols (e.g., ["BTCUSDT", "ETHUSDT", "BNBUSDT"])
            lookback_hours: Number of hours of historical data to fetch (default: 4320 = 180 days)
            timeframe: Timeframe for candles (e.g., "1m", "5m", "1h", "4h", "1d")
        """
        self.client = client
        self.assets = assets
        self.lookback_hours = lookback_hours
        self.timeframe = timeframe
        self.computation_date = datetime.utcnow()

    async def get_top_k_assets(
        self, k: int, quote_asset: str = "USDT", exclude_indices: bool = True
    ) -> List[str]:
        """Fetch top K assets by 24h trading volume.

        Args:
            k: Number of top assets to retrieve
            quote_asset: Quote asset to filter by (default: USDT)
            exclude_indices: Whether to exclude index/derivative assets (default: True)

        Returns:
            List of top K asset symbols

        Raises:
            BinanceClientError: If unable to fetch market data
        """
        logger.info(f"Fetching top {k} assets by 24h volume (quote: {quote_asset})...")

        # Common index/derivative tokens to exclude
        index_keywords = (
            {
                "DOM",  # Dominance indices (BTCDOM, ETHDOM, etc.)
                "DEFI",  # DeFi indices
                "NFT",  # NFT indices
                "LEVERAGE",  # Leverage tokens
                "BULL",  # Leveraged bullish tokens
                "BEAR",  # Leveraged bearish tokens
            }
            if exclude_indices
            else set()
        )

        try:
            # Fetch all trading pairs
            exchange_info = await self.client.get_exchange_info()

            # Filter symbols with the specified quote asset, excluding indices
            usdt_symbols = [
                s["symbol"]
                for s in exchange_info.get("symbols", [])
                if s["symbol"].endswith(quote_asset)
                and s.get("status") == "TRADING"
                and not any(idx in s["symbol"] for idx in index_keywords)
            ]

            logger.info(
                f"Found {len(usdt_symbols)} active trading pairs with {quote_asset}"
                + (" (excluding indices)" if exclude_indices else "")
            )

            # Fetch 24h ticker data for all symbols to get volume
            volumes = {}
            failed_symbols = []

            for i, symbol in enumerate(usdt_symbols):
                if (i + 1) % 50 == 0:
                    logger.info(f"Fetching volume data: {i+1}/{len(usdt_symbols)}")

                try:
                    ticker_data = await self.client.get_ticker_24h(symbol)
                    # Use quote_volume for 24h volume in quote asset (USDT)
                    # This is the most reliable measure of trading activity
                    volume = float(ticker_data.get("quote_volume", 0))
                    if volume > 0:
                        volumes[symbol] = volume
                except Exception as e:
                    logger.debug(f"Failed to fetch ticker for {symbol}: {e}")
                    failed_symbols.append(symbol)

            if failed_symbols:
                logger.warning(
                    f"Failed to fetch volume for {len(failed_symbols)} symbols"
                )

            if not volumes:
                raise Exception("No volume data could be retrieved")

            # Sort by volume and get top K
            sorted_assets = sorted(volumes.items(), key=lambda x: x[1], reverse=True)
            top_k_assets = [symbol for symbol, _ in sorted_assets[:k]]

            logger.info(f"Top {k} assets by 24h volume:")
            for i, (symbol, volume) in enumerate(sorted_assets[:k], 1):
                logger.info(f"  {i}. {symbol}: {volume:.0f}")

            return top_k_assets

        except Exception as e:
            logger.error(f"Error fetching top K assets: {e}")
            raise

    def _validate_output(self, stats: Dict) -> Tuple[bool, Optional[str]]:
        """Validate computed PCA statistics.

        Args:
            stats: Dictionary containing PCA statistics

        Returns:
            Tuple of (is_valid, error_message)
        """
        # Check for NaN or Inf in critical fields
        eigenvectors = np.array(stats["pca"]["eigenvectors"])
        eigenvalues = np.array(stats["pca"]["eigenvalues"])

        if np.any(np.isnan(eigenvectors)) or np.any(np.isinf(eigenvectors)):
            return False, "NaN or Inf detected in eigenvectors"

        if np.any(np.isnan(eigenvalues)) or np.any(np.isinf(eigenvalues)):
            return False, "NaN or Inf detected in eigenvalues"

        # Check variance explained is at least 70%
        cumulative_variance = stats["pca"]["cumulative_variance"]
        if cumulative_variance[-1] < 0.70:
            return (
                False,
                f"Cumulative variance {cumulative_variance[-1]:.2%} < 70% threshold",
            )

        # Check asset count matches
        if len(stats["assets"]) != len(self.assets):
            return (
                False,
                f"Asset count mismatch: expected {len(self.assets)}, got {len(stats['assets'])}",
            )

        # Check z-score stats have zero mean and unit std (approximately)
        for pc_key, pc_stats in stats["z_score_stats"].items():
            mean = pc_stats["mean"]
            std = pc_stats["std"]
            if abs(mean) > 0.1:  # Allow some drift
                logger.warning(f"{pc_key} mean={mean:.4f} (expected ~0)")
            if abs(std - 1.0) > 0.1:  # Allow some drift
                logger.warning(f"{pc_key} std={std:.4f} (expected ~1)")

        return True, None

    async def fetch_historical_data(
        self, start_date: datetime, end_date: datetime
    ) -> pd.DataFrame:
        """Fetch historical OHLCV data for all assets.

        Args:
            start_date: Start date for historical data
            end_date: End date for historical data

        Returns:
            DataFrame with columns [timestamp, ASSET1, ASSET2, ...] containing closing prices

        Raises:
            ValueError: If data fetch fails or insufficient data
        """
        logger.info(
            f"Fetching historical data from {start_date.date()} to {end_date.date()}"
        )
        logger.info(f"Assets: {', '.join(self.assets)}")
        logger.info(
            f"Timeframe: {self.timeframe}, Lookback: {self.lookback_hours} hours"
        )

        data_frames = {}

        for symbol in self.assets:
            logger.info(f"Fetching {symbol} data...")
            try:
                # Fetch OHLCV data in batches
                # Each candle is timeframe duration, so calculate needed limit
                estimated_candles = (
                    self.lookback_hours * 60
                ) // self._get_timeframe_minutes(self.timeframe)

                # Fetch in batches of max 500 candles
                batch_size = 1000
                timeframe_minutes = self._get_timeframe_minutes(self.timeframe)
                batch_duration_ms = int(batch_size * timeframe_minutes * 60 * 1000)

                all_candlesticks = []
                current_start_time = int(start_date.timestamp() * 1000)
                end_time_ms = int(end_date.timestamp() * 1000)

                batch_count = 0
                total_candles_fetched = 0

                while current_start_time < end_time_ms:
                    batch_count += 1
                    current_end_time = min(
                        current_start_time + batch_duration_ms, end_time_ms
                    )

                    # Log batch info
                    batch_start_dt = datetime.fromtimestamp(
                        current_start_time / 1000, tz=timezone.utc
                    )
                    batch_end_dt = datetime.fromtimestamp(
                        current_end_time / 1000, tz=timezone.utc
                    )
                    logger.info(
                        f"  {symbol} batch {batch_count}: fetching {batch_start_dt.date()} to {batch_end_dt.date()}"
                    )

                    try:
                        candlesticks = await self.client.fetch_ohlcv(
                            symbol=symbol,
                            timeframe=self.timeframe,
                            limit=batch_size,
                            start_time=current_start_time,
                            end_time=current_end_time,
                        )
                    except Exception as e:
                        raise ValueError(
                            f"Failed to fetch {symbol} batch {batch_count}: {e}"
                        )

                    if not candlesticks:
                        # No more data available
                        logger.info(
                            f"  {symbol} batch {batch_count}: no more data available"
                        )
                        break

                    all_candlesticks.extend(candlesticks)
                    total_candles_fetched += len(candlesticks)

                    logger.info(
                        f"  {symbol} batch {batch_count}: fetched {len(candlesticks)} candles (total: {total_candles_fetched})"
                    )

                    # Move to next batch (start from last candle's end time)
                    last_candle_time = candlesticks[-1].timestamp
                    current_start_time = last_candle_time + (
                        timeframe_minutes * 60 * 1000
                    )
                    await asyncio.sleep(10)

                if not all_candlesticks:
                    raise ValueError(f"No data returned for {symbol}")

                # Convert Candlestick objects to DataFrame with close prices
                timestamps = [c.timestamp for c in all_candlesticks]
                closes = [c.close for c in all_candlesticks]

                df = pd.DataFrame(
                    {
                        "timestamp": timestamps,
                        "close": closes,
                    }
                )
                df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
                df = df.set_index("timestamp")
                df["close"] = pd.to_numeric(df["close"])

                # Convert timezone-aware dates to naive UTC for comparison with API data
                filter_start = start_date.replace(tzinfo=None)
                filter_end = end_date.replace(tzinfo=None)

                # Filter by date range
                df = df[(df.index >= filter_start) & (df.index <= filter_end)]

                if len(df) == 0:
                    raise ValueError(
                        f"No data for {symbol} in range {start_date} to {end_date}"
                    )

                logger.info(
                    f"  {symbol}: {len(df)} candles from {df.index[0]} to {df.index[-1]} ({batch_count} batches)"
                )
                data_frames[symbol] = df["close"]

            except Exception as e:
                logger.error(f"Error fetching {symbol}: {e}")
                raise

        # Merge all symbols into single DataFrame with aligned timestamps
        combined_df = pd.concat(data_frames, axis=1)
        combined_df.columns = self.assets

        # Forward fill then backward fill to handle any gaps
        combined_df = combined_df.ffill().bfill()

        if combined_df.isna().any().any():
            raise ValueError("Data contains NaN values after gap filling")

        logger.info(
            f"Combined dataset: {len(combined_df)} rows, {len(self.assets)} assets"
        )
        return combined_df

    @staticmethod
    def _get_timeframe_minutes(timeframe: str) -> int:
        """Convert timeframe string to minutes.

        Args:
            timeframe: Timeframe string (e.g., "1m", "5m", "1h", "4h", "1d")

        Returns:
            Number of minutes in timeframe
        """
        mapping = {
            "1m": 1,
            "5m": 5,
            "15m": 15,
            "30m": 30,
            "1h": 60,
            "4h": 240,
            "1d": 1440,
        }
        if timeframe not in mapping:
            raise ValueError(f"Unknown timeframe: {timeframe}")
        return mapping[timeframe]

    def compute_pca_statistics(self, price_data: pd.DataFrame) -> Dict:
        """Compute PCA statistics from price data using log returns.

        Args:
            price_data: DataFrame with shape (n_samples, n_assets) containing closing prices

        Returns:
            Dictionary with:
                - eigenvectors: (n_assets, n_components) array
                - eigenvalues: (n_components,) array
                - variance_explained: list of variance ratios
                - cumulative_variance: list of cumulative variance ratios
                - correlation_matrix: (n_assets, n_assets) correlation matrix
                - z_score_stats: dict with mean/std for each PC (from returns)
                - residual_stats: dict with mean/std for residuals
                - metadata: dict with computation metadata
        """
        logger.info("Computing PCA statistics...")

        # Extract close prices as numpy array
        prices = price_data.values.astype(np.float64)
        n_samples_prices, n_assets = prices.shape

        logger.info(
            f"Computing log returns from {n_samples_prices} price samples for {n_assets} assets..."
        )

        # Compute log returns: r_t = log(P_t / P_{t-1})
        # This makes the data stationary and more suitable for PCA
        returns = np.log(prices[1:] / prices[:-1])
        n_samples = returns.shape[0]

        if n_samples < n_assets:
            raise ValueError(
                f"Insufficient data: {n_samples} return samples < {n_assets} assets"
            )

        logger.info(f"Computing covariance matrix from {n_samples} return samples...")

        # Compute covariance matrix from returns
        cov_matrix = np.cov(returns.T)

        # Compute correlation matrix from returns
        corr_matrix = np.corrcoef(returns.T)

        # Eigendecomposition
        logger.info("Running eigendecomposition...")
        eigenvalues, eigenvectors = np.linalg.eigh(cov_matrix)

        # Sort by eigenvalues in descending order
        idx = np.argsort(eigenvalues)[::-1]
        eigenvalues = eigenvalues[idx]
        eigenvectors = eigenvectors[:, idx]

        # Use all components for now (can be limited later if needed)
        n_components = len(eigenvalues)

        # Compute variance explained
        variance_explained = eigenvalues / np.sum(eigenvalues)
        cumulative_variance = np.cumsum(variance_explained)

        logger.info(
            f"Variance explained (first 3 components): {variance_explained[:3]}"
        )
        logger.info(f"Cumulative variance: {cumulative_variance[-1]:.2%}")

        # Project returns onto eigenvectors to get principal components
        logger.info("Computing z-score statistics for principal components...")
        principal_components = returns @ eigenvectors

        # Compute mean and std for each principal component (from returns)
        z_score_stats = {}
        for i in range(n_components):
            pc_data = principal_components[:, i]
            z_score_stats[f"pc_{i+1}"] = {
                "mean": float(np.mean(pc_data)),
                "std": float(np.std(pc_data)),
            }

        # Compute residuals: difference between actual returns and PCA reconstruction
        logger.info("Computing residual statistics...")
        # Reconstruct returns using all principal components
        reconstructed_returns = principal_components @ eigenvectors.T
        residuals = returns - reconstructed_returns

        # Compute residual statistics (per asset)
        residual_stats = {}
        for i, asset in enumerate(self.assets):
            asset_residuals = residuals[:, i]
            residual_stats[asset] = {
                "mean": float(np.mean(asset_residuals)),
                "std": float(np.std(asset_residuals)),
                "min": float(np.min(asset_residuals)),
                "max": float(np.max(asset_residuals)),
            }

        logger.info(
            f"Residual analysis: mean abs residual = {np.mean(np.abs(residuals)):.6f}"
        )
        logger.info("PCA statistics computed successfully")

        return {
            "eigenvectors": eigenvectors.tolist(),  # (n_assets, n_components)
            "eigenvalues": eigenvalues.tolist(),  # (n_components,)
            "variance_explained": variance_explained.tolist(),
            "cumulative_variance": cumulative_variance.tolist(),
            "correlation_matrix": corr_matrix.tolist(),
            "z_score_stats": z_score_stats,
            "residual_stats": residual_stats,
            "metadata": {
                "assets": self.assets,
                "computation_date": self.computation_date.isoformat() + "Z",
                "data_start": price_data.index[0].isoformat(),
                "data_end": price_data.index[-1].isoformat(),
                "n_samples": n_samples,
                "n_price_samples": n_samples_prices,
                "n_assets": n_assets,
                "n_components": n_components,
                "lookback_hours": self.lookback_hours,
                "timeframe": self.timeframe,
                "uses_returns": True,
            },
        }

    async def run(self, output_path: Path) -> PCABasketStatistics:
        """Main execution: fetch data, compute PCA, validate, and save results.

        Args:
            output_path: Path to save output JSON file

        Returns:
            PCABasketStatistics object with computed PCA statistics

        Raises:
            ValueError: If computation or validation fails
        """
        # Calculate date range
        end_date = datetime.now(timezone.utc)
        start_date = end_date - timedelta(hours=self.lookback_hours)

        logger.info(f"Starting PCA statistics computation")
        logger.info(f"Date range: {start_date.date()} to {end_date.date()}")

        # Fetch historical data
        price_data = await self.fetch_historical_data(start_date, end_date)

        # Compute PCA statistics
        stats_dict = self.compute_pca_statistics(price_data)

        # Create metadata object
        metadata = PCAStatisticsMetadata(
            assets=self.assets,
            computation_date=self.computation_date.isoformat() + "Z",
            data_start=price_data.index[0].isoformat(),
            data_end=price_data.index[-1].isoformat(),
            n_samples=stats_dict["metadata"]["n_samples"],
            n_assets=stats_dict["metadata"]["n_assets"],
            n_components=stats_dict["metadata"]["n_components"],
            lookback_hours=self.lookback_hours,
            timeframe=self.timeframe,
            uses_returns=stats_dict["metadata"]["uses_returns"],
        )

        # Create PCA component stats object
        pca_stats = PCAComponentStats(
            n_components=stats_dict["metadata"]["n_components"],
            variance_explained=stats_dict["variance_explained"],
            cumulative_variance=stats_dict["cumulative_variance"],
            eigenvectors=stats_dict["eigenvectors"],
            eigenvalues=stats_dict["eigenvalues"],
            correlation_matrix=stats_dict["correlation_matrix"],
        )

        # Create z-score stats objects
        z_score_stats_obj = {
            pc_key: ZScoreStats(**stats)
            for pc_key, stats in stats_dict["z_score_stats"].items()
        }

        # Create residual stats objects
        residual_stats_obj = {
            asset: ResidualStats(**stats)
            for asset, stats in stats_dict["residual_stats"].items()
        }

        # Create basket statistics object
        basket_stats = PCABasketStatistics(
            basket_id=f"{'_'.join([a.lower() for a in self.assets])}_v1",
            assets=self.assets,
            computation_date=self.computation_date.isoformat() + "Z",
            data_period={
                "start": price_data.index[0].isoformat(),
                "end": price_data.index[-1].isoformat(),
                "hours": self.lookback_hours,
            },
            pca=pca_stats,
            z_score_stats=z_score_stats_obj,
            residual_stats=residual_stats_obj,
            metadata=metadata,
        )

        # Validate using dict form (for backward compatibility with existing validation)
        is_valid, error_msg = self._validate_output(basket_stats.model_dump())
        if not is_valid:
            raise ValueError(f"Validation failed: {error_msg}")

        logger.info(f"Validation passed")

        # Save to JSON using model_dump to ensure proper serialization
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w") as f:
            json.dump(basket_stats.model_dump(), f, indent=2)

        logger.info(f"PCA statistics saved to {output_path}")
        return basket_stats


async def main():
    """Main entry point with CLI argument parsing."""
    parser = argparse.ArgumentParser(
        description="Compute PCA statistics from historical market data"
    )
    parser.add_argument(
        "--assets",
        type=str,
        default=None,
        help="Comma-separated list of assets (e.g., BTCUSDT,ETHUSDT,BNBUSDT). Either --assets or --top-k must be specified.",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=None,
        help="Fetch top K assets by 24h trading volume instead of specifying assets manually (e.g., 10, 20)",
    )
    parser.add_argument(
        "--quote-asset",
        type=str,
        default="USDT",
        help="Quote asset to filter by when using --top-k (default: USDT)",
    )
    parser.add_argument(
        "--lookback-hours",
        type=int,
        default=4320,
        help="Number of hours of historical data to fetch (default: 4320 = 180 days)",
    )
    parser.add_argument(
        "--timeframe",
        type=str,
        default="1h",
        help="Candle timeframe (e.g., 1m, 5m, 1h, 4h, 1d; default: 1h)",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="config/pca_stats.json",
        help="Output JSON file path (default: config/pca_stats.json)",
    )
    parser.add_argument(
        "--config",
        type=str,
        default="config/config.yaml",
        help="Path to config.yaml file (default: config/config.yaml)",
    )
    parser.add_argument(
        "--testnet",
        action="store_true",
        help="Use Binance testnet (default: mainnet)",
    )

    args = parser.parse_args()

    # Validate that either --assets or --top-k is specified
    if not args.assets and not args.top_k:
        parser.error("Either --assets or --top-k must be specified")

    if args.assets and args.top_k:
        parser.error("Cannot specify both --assets and --top-k")

    # Parse assets
    if args.assets:
        assets = [a.strip() for a in args.assets.split(",")]
        if not assets:
            parser.error("At least one asset must be specified")
    else:
        # Will fetch top-k assets later
        assets = None

    output_path = Path(args.output)

    # Load configuration
    settings = Settings.from_yaml(args.config)
    configure_logging(**settings.logging.model_dump())

    logger.info(f"Initializing Binance client")

    # Override mode if --testnet is specified (the script defaults to
    # testnet via the YAML; the flag forces it explicitly so live runs
    # are intentional). ADR-011: mode is the image's mode, not a runtime
    # switch on the config; the script's caller picks the right image.
    if args.testnet:
        settings.binance.mode = "testnet"

    # Initialize client
    try:
        client = BinanceClient(settings.binance)
    except ValueError as e:
        logger.error(f"Failed to initialize Binance client: {e}")
        return 1

    # Create PCA computer instance
    try:
        computer = PCAStatisticsComputer(
            client=client,
            assets=assets or [],  # Placeholder if fetching top-k
            lookback_hours=args.lookback_hours,
            timeframe=args.timeframe,
        )

        # Fetch top-k assets if specified
        if args.top_k:
            try:
                assets = await computer.get_top_k_assets(
                    k=args.top_k, quote_asset=args.quote_asset
                )
                computer.assets = assets
                # Update output path to include top-k info
                if args.output == "config/pca_stats.json":
                    output_path = Path(
                        f"config/pca_stats_top{args.top_k}_{args.quote_asset}.json"
                    )
            except Exception as e:
                logger.error(f"Failed to fetch top {args.top_k} assets: {e}")
                return 1

        # Run PCA computation
        await computer.run(output_path)
        logger.info("PCA statistics computation completed successfully")
        return 0
    except Exception as e:
        logger.error(f"PCA statistics computation failed: {e}", exc_info=True)
        return 1


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    exit(exit_code)
