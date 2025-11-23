"""Multivariate arbitrage strategy using pre-computed PCA statistics.

This module implements a statistical arbitrage strategy that trades baskets
of correlated assets using Principal Component Analysis (PCA):

1. Loads pre-computed PCA statistics (eigenvectors, eigenvalues, z-score distributions)
2. Projects live prices onto eigenvectors in real-time
3. Opens positions when principal components deviate significantly (high z-score)
4. Closes positions when components mean-revert or positions timeout
5. Ensures expected profit exceeds commission costs before entering

Key differences from PairsStrategy:
- Uses pre-computed statistics (computed offline) instead of computing on-the-fly
- Handles 3-10 correlated assets instead of just 2
- Fast projection (no PCA computation): <0.2ms per bar
- Multi-leg signals with hedge ratios from eigenvectors
"""

import asyncio
import json
import time
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from src.domain import (
    PCABasketStatistics,
    Position,
    Signal,
    TickData,
    TradeLeg,
    ZScoreStats,
)
from src.monitoring.metrics import trading_signal_count
from src.position_manager import PositionManager
from src.strategies.base_strategy import BaseStrategy
from src.strategies.price_tracker import PriceTracker
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.utils.logging import logger

warnings.filterwarnings("ignore", category=np.exceptions.RankWarning)


# ============================================================================
# Data Models
# ============================================================================


@dataclass(frozen=True)
class PCAProjection:
    """Results from projecting prices onto PCA eigenvectors.

    Attributes:
        principal_components: Projected PC values (one per component)
        z_scores: Standardized PC values using pre-computed mean/std
        max_z_score: Maximum absolute z-score across all components
        dominant_component_idx: Index of component with largest |z-score|
        residuals: Unexplained returns (actual - reconstructed)
        residual_z_scores: Standardized residuals per asset using pre-computed stats
        max_residual_z_score: Maximum absolute residual z-score across assets
    """

    principal_components: np.ndarray
    z_scores: np.ndarray
    max_z_score: float
    dominant_component_idx: int
    residuals: np.ndarray
    residual_z_scores: np.ndarray
    max_residual_z_score: float

    def __post_init__(self):
        """Validate projection results."""
        if len(self.z_scores) != len(self.principal_components):
            raise ValueError("z_scores and principal_components must have same length")
        if len(self.residual_z_scores) != len(self.residuals):
            raise ValueError("residual_z_scores and residuals must have same length")


@dataclass(frozen=True)
class ProfitAnalysis:
    """Expected profit analysis for a potential trade.

    Attributes:
        expected_profit_pct: Expected profit as % of position value
        total_commission_pct: Total commission cost as % (n_assets trades × 2)
        min_required_pct: Minimum required profit (commission + margin)
        is_profitable: True if expected profit > min_required
    """

    expected_profit_pct: float
    total_commission_pct: float
    min_required_pct: float
    is_profitable: bool


class MultivariantStrategyConfig(BaseModel):
    """Configuration for MultivariantStrategy using pre-computed PCA statistics.

    All parameters must be specified; no defaults except where noted.
    """

    # Reference to pre-computed statistics
    pca_stats_id: str = "basket_btc_eth_bnb_v1"  # Identifier for this basket
    pca_stats_path: Optional[str] = (
        "config/pca_stats.json"  # Path to JSON file; if None, load from pca_stats_id
    )

    # Entry/exit thresholds (applied to pre-computed z-scores)
    zscore_entry: float = 2.0  # Entry when any |PC z-score| > this
    zscore_exit: float = 0.5  # Exit when all |PC z-scores| < this

    # Position management
    basket_capital_usd: float = 1000.0  # Total capital to allocate to this basket
    max_positions: int = 1  # Max concurrent active baskets
    max_holding_period: int = 86400  # Seconds, default 24 hours

    # Risk filters (validation against pre-computed statistics)
    min_correlation: float = 0.6  # Min correlation from pre-computed stats
    max_component_weight: float = 0.5  # No single asset dominates
    min_variance_explained: float = 0.70  # Min variance from first N components

    # Statistics freshness validation
    max_stats_age_days: int = 30  # Alert if stats older than this

    # Commission & profitability
    commission_rate: float = 0.0005  # 0.05% per trade
    min_profit_margin_pct: float = 0.003  # 0.3% safety margin above commission

    # Data processing
    stream_prefix: str = "market_data"
    ema_period: int = 1  # Period for exponential moving average
    tick_accumulation_period: float = 0.5  # Seconds to accumulate ticks

    # Logging
    log_interval: float = 5.0  # Seconds between periodic logs


# ============================================================================
# Main Strategy Class
# ============================================================================


class MultivariantStrategy(BaseStrategy):
    """Statistical arbitrage strategy for correlated asset baskets using PCA."""

    strategy_name = "multivariant_strategy"

    def __init__(
        self,
        config: MultivariantStrategyConfig,
        position_manager: PositionManager,
        publisher: Optional[BasePublisher] = None,
        consumer: Optional[BaseConsumer] = None,
    ):
        super().__init__()

        # Core configuration
        self.config = config
        self.pca_stats_id = config.pca_stats_id
        self.pca_stats_path = config.pca_stats_path
        self.zscore_entry = config.zscore_entry
        self.zscore_exit = config.zscore_exit
        self.basket_capital_usd = config.basket_capital_usd
        self.max_positions = config.max_positions
        self.max_holding_period = config.max_holding_period
        self.commission_rate = config.commission_rate
        self.min_profit_margin_pct = config.min_profit_margin_pct
        self.max_stats_age_days = config.max_stats_age_days

        # Components
        self.position_manager = position_manager
        self.publisher = publisher
        self.consumer = consumer
        self.is_listening = False

        # PCA statistics (loaded at startup)
        self.statistics: Optional[PCABasketStatistics] = None
        self.assets: List[str] = []
        self.n_assets: int = 0
        self.n_components: int = 0
        self.eigenvectors: Optional[np.ndarray] = None
        self.z_score_stats: Dict[str, ZScoreStats] = {}
        self.residual_stats: Dict[str, dict] = {}  # Per-asset residual mean/std

        # Price trackers for each asset in basket
        self.price_trackers: Dict[str, PriceTracker] = {}

        # Logging timers
        self.log_interval = config.log_interval
        self.last_log_time: Dict[str, float] = {
            "market": 0,
            "insufficient_data": 0,
            "exit_eval": 0,
            "entry_eval": 0,
        }

        logger.info(
            f"MultivariantStrategy initialized with config: "
            f"pca_stats_id={self.pca_stats_id}, "
            f"z_entry={self.zscore_entry}, "
            f"z_exit={self.zscore_exit}, "
            f"basket_capital={self.basket_capital_usd}USD, "
            f"max_positions={self.max_positions}"
        )

    # ========================================================================
    # Lifecycle
    # ========================================================================

    def start_listening(self) -> None:
        """Start listening for tick data from consumer."""
        if not self.consumer:
            logger.error("Consumer not configured; cannot start listening.")
            return

        logger.info("MultivariantStrategy starting to listen for tick data")
        self.is_listening = True
        self.consumer.start()

    def stop_listening(self) -> None:
        """Stop listening for tick data."""
        self.is_listening = False
        if self.consumer:
            self.consumer.stop()
            logger.info("MultivariantStrategy stopped listening for tick data")

    async def load_pca_statistics(self) -> None:
        """Load pre-computed PCA statistics from file or initialize from config.

        Raises:
            FileNotFoundError: If stats file specified but not found
            ValueError: If statistics are invalid or incomplete
        """
        logger.info(f"Loading PCA statistics for {self.pca_stats_id}...")

        stats = None

        # Try to load from file if path specified
        if self.pca_stats_path:
            stats_path = Path(self.pca_stats_path)
            if not stats_path.exists():
                raise FileNotFoundError(
                    f"PCA statistics file not found: {self.pca_stats_path}"
                )

            logger.info(f"Loading statistics from file: {self.pca_stats_path}")
            with open(stats_path, "r") as f:
                stats_dict = json.load(f)
                stats = PCABasketStatistics(**stats_dict)
        else:
            # TODO: Load from database using pca_stats_id
            # For now, require file path
            raise ValueError(
                f"pca_stats_path must be specified or database loading not yet implemented"
            )

        # Validate statistics
        self._validate_statistics(stats)

        # Extract components
        self.statistics = stats
        self.assets = stats.assets
        self.n_assets = len(self.assets)
        self.n_components = stats.pca.n_components
        self.eigenvectors = np.array(stats.pca.eigenvectors)

        self.z_score_stats = {
            f"pc_{i}": (
                stats.z_score_stats[f"pc_{i}"]
                if isinstance(stats.z_score_stats[f"pc_{i}"], ZScoreStats)
                else ZScoreStats(**stats.z_score_stats[f"pc_{i}"])
            )
            for i in range(1, self.n_components + 1)
        }

        # Load residual statistics (per asset)
        self.residual_stats = {}
        if stats.residual_stats:
            for asset, res_stats in stats.residual_stats.items():
                if isinstance(res_stats, dict):
                    self.residual_stats[asset] = res_stats
                else:
                    self.residual_stats[asset] = res_stats.model_dump()

        # Initialize price trackers for each asset
        for asset in self.assets:
            self.price_trackers[asset] = PriceTracker(
                symbol=asset,
                lookback_period=1,  # Fixed lookback for Z-score baseline
                ema_period=self.config.ema_period,
                tick_accumulation_period=self.config.tick_accumulation_period,
            )

        # Configure consumer to listen to all assets
        if self.consumer:
            self.consumer.parser = lambda data: TickData(**json.loads(data["data"]))
            for asset in self.assets:
                self.consumer.register_callback(
                    f"{self.config.stream_prefix}:{asset}", self.on_tick
                )

        logger.info(
            f"Loaded PCA statistics: {self.n_assets} assets, "
            f"{self.n_components} components, "
            f"variance_explained={stats.pca.cumulative_variance[-1]:.2%}"
        )

    def _validate_statistics(self, stats: PCABasketStatistics) -> None:
        """Validate loaded statistics meet all requirements.

        Raises:
            ValueError: If any validation fails
        """
        # Check freshness
        computation_date = datetime.fromisoformat(stats.computation_date)
        age_days = (datetime.now(timezone.utc) - computation_date).days
        if age_days > self.max_stats_age_days:
            logger.warning(
                f"PCA statistics are {age_days} days old (max {self.max_stats_age_days}); "
                f"consider recomputing"
            )

        # Check that PCA was computed from returns (required for our projection logic)
        if not stats.metadata.uses_returns:
            raise ValueError(
                "PCA statistics must be computed from log returns, not raw prices. "
                "Please recompute statistics with uses_returns=True."
            )

        # Check variance explained
        total_variance = stats.pca.cumulative_variance[-1]
        if total_variance < self.config.min_variance_explained:
            raise ValueError(
                f"Variance explained {total_variance:.2%} < "
                f"minimum {self.config.min_variance_explained:.2%}"
            )

        # Check correlation matrix
        corr = np.array(stats.pca.correlation_matrix)
        if not np.allclose(corr, corr.T):
            raise ValueError("Correlation matrix is not symmetric")

        if np.any((corr < -1.0) | (corr > 1.0)):
            raise ValueError("Correlation matrix values out of [-1, 1] range")

        # Check eigenvector orthogonality
        eigenvectors = np.array(stats.pca.eigenvectors)
        # Columns should be orthonormal
        dots = eigenvectors.T @ eigenvectors
        if not np.allclose(dots, np.eye(eigenvectors.shape[1]), atol=1e-5):
            logger.warning(
                "Eigenvectors are not perfectly orthonormal; may affect results"
            )

        # Check z-score stats
        for i, (key, z_stats) in enumerate(stats.z_score_stats.items()):
            if not (-0.1 < z_stats.mean < 0.1):
                logger.warning(
                    f"{key} mean {z_stats.mean:.4f} deviates from 0; "
                    f"check computation"
                )
            if not (0.9 < z_stats.std < 1.1):
                logger.warning(
                    f"{key} std {z_stats.std:.4f} deviates from 1; "
                    f"check computation"
                )

        logger.info("PCA statistics validation passed")

    # ========================================================================
    # Tick Processing
    # ========================================================================

    async def on_tick(self, tick: TickData) -> None:
        """Handle incoming tick data and react immediately."""
        try:
            # Validate statistics loaded
            if self.statistics is None:
                logger.warning(
                    "Tick received but statistics not loaded; ignoring until ready"
                )
                return

            # Add tick to tracker
            if tick.symbol not in self.price_trackers:
                logger.warning(f"Tick for unknown asset: {tick.symbol}; ignoring")
                return

            tracker = self.price_trackers[tick.symbol]
            tracker.add_tick(tick.price)

            # React to every tick if we have sufficient historical data
            if self._has_sufficient_data():
                await self.process()
            else:
                self._log_throttled(
                    "insufficient_data",
                    f"Insufficient data for some assets: "
                    + ", ".join(
                        f"{asset}={self.price_trackers[asset].get_buffer_size()}/100"
                        for asset in self.assets
                    ),
                )
        except Exception as e:
            logger.error(f"Error processing tick for {tick.symbol}: {e}")

    async def process(self) -> Optional[Signal]:
        """Main strategy processing: compute returns, project, manage positions.

        Returns:
            Signal if opened, None otherwise
        """
        try:
            # Step 1: Get current prices for all assets
            prices = self._get_current_prices()

            # Step 2: Compute log returns from previous prices
            returns = self._compute_returns(prices)

            # Skip processing on first tick (no returns yet)
            if returns is None:
                self._log_throttled(
                    "insufficient_data",
                    "First observation: storing prices, no returns to process yet",
                )
                return None

            # Step 3: Project returns onto eigenvectors and compute z-scores
            projection = self._project_and_normalize(returns)

            # Step 4: Get active positions
            active_positions = await self.position_manager.get_active_positions(
                self.strategy_name
            )

            # Step 5: Manage exits (close existing positions if needed)
            await self._manage_exits(projection, active_positions)

            # Step 6: Manage entries (open new positions if criteria met)
            await self._manage_entries(projection, prices, len(active_positions))

        except Exception as e:
            logger.error(f"Error in process(): {e}", exc_info=True)
            raise

        return None

    def get_metrics(self) -> Dict:
        """Get strategy state and metrics."""
        return {
            "strategy": self.strategy_name,
            "pca_stats_id": self.pca_stats_id,
            "assets": self.assets,
            "buffer_sizes": {
                asset: self.price_trackers[asset].get_buffer_size()
                for asset in self.assets
                if asset in self.price_trackers
            },
            "statistics_loaded": self.statistics is not None,
        }

    # ========================================================================
    # Price Data Access
    # ========================================================================

    def _has_sufficient_data(self) -> bool:
        """Check if all assets have enough data for analysis.

        Requires historical data AND current period data.
        """
        if not self.assets:
            return False
        return all(
            self.price_trackers[asset].has_sufficient_data() for asset in self.assets
        )

    def _get_current_prices(self) -> np.ndarray:
        """Get current prices for all assets in basket order.

        Returns:
            Array of shape (n_assets,) with current prices
        """
        prices = np.array(
            [self.price_trackers[asset].get_current_price() for asset in self.assets]
        )

        # Validate
        if np.any(prices <= 0) or np.any(np.isnan(prices)) or np.any(np.isinf(prices)):
            raise ValueError(f"Invalid prices for {self.assets}: {prices}")

        return prices

    def _compute_returns(self, current_prices: np.ndarray) -> Optional[np.ndarray]:
        """Compute log returns from previous to current prices using price trackers.

        Args:
            current_prices: Current prices shape (n_assets,) (same as current_ema)

        Returns:
            Log returns shape (n_assets,) or None if insufficient historical data
        """
        # Get historical prices + current for each asset
        previous_prices = []
        for asset in self.assets:
            tracker = self.price_trackers[asset]
            prices_with_current = tracker.get_prices_with_current()

            # Need at least 2 price points to compute return
            if len(prices_with_current) < 2:
                return None

            # Use the second-to-last price (previous stored EMA)
            previous_prices.append(prices_with_current[-2])

        previous_prices = np.array(previous_prices)

        # Compute log returns: r_t = log(P_t) - log(P_{t-1})
        returns = np.log(current_prices) - np.log(previous_prices)

        return returns  # ========================================================================

    # PCA Projection
    # ========================================================================

    def _project_and_normalize(self, returns: np.ndarray) -> PCAProjection:
        """Project current returns onto eigenvectors and compute z-scores.

        Also computes residuals (unexplained returns) for signal quality check.
        Lightweight operation: <0.2ms for 3-5 assets.

        Args:
            returns: Current log returns shape (n_assets,)

        Returns:
            PCAProjection with principal components, z-scores, and residuals
        """
        # Project returns onto eigenvectors
        # returns (n_assets,) @ eigenvectors (n_assets, n_components) = (n_components,)
        principal_components = returns @ self.eigenvectors

        # Compute z-scores using pre-computed mean/std from training data
        z_scores = np.zeros(self.n_components)
        for i in range(self.n_components):
            pc_key = f"pc_{i + 1}"
            mean = self.z_score_stats[pc_key].mean
            std = self.z_score_stats[pc_key].std
            z_scores[i] = (principal_components[i] - mean) / (std + 1e-10)

        # Compute residuals: difference between actual returns and PCA reconstruction
        # reconstructed = PC @ eigenvectors.T gives the part explained by PCA
        reconstructed_returns = principal_components @ self.eigenvectors.T
        residuals = returns - reconstructed_returns

        # Compute residual z-scores using pre-computed residual stats
        residual_z_scores = np.zeros(self.n_assets)
        for i, asset in enumerate(self.assets):
            if asset in self.residual_stats:
                res_mean = self.residual_stats[asset].get("mean", 0.0)
                res_std = self.residual_stats[asset].get("std", 1.0)
                residual_z_scores[i] = (residuals[i] - res_mean) / (res_std + 1e-10)
            else:
                # Fallback if residual stats missing
                residual_z_scores[i] = 0.0

        # Find dominant component (skip PC1 which represents market trend, not spread)
        # We want PC2+ which capture relative mispricings that mean-revert
        z_scores_abs = np.abs(z_scores)
        # Find max z-score among PC2, PC3, ... (indices 1+)
        max_z_in_spreads = np.max(z_scores_abs[1:])
        dominant_idx = int(np.argmax(z_scores_abs[1:])) + 1  # +1 to skip PC1
        max_z_score = float(max_z_in_spreads)

        max_residual_z_score = float(np.max(np.abs(residual_z_scores)))

        # Log periodically
        self._log_throttled(
            "market",
            f"PCA projection: dominant_pc={dominant_idx}, "
            f"z_score={z_scores[dominant_idx]:.4f}, "
            f"max_abs_z={max_z_score:.4f}, "
            f"max_residual_z={max_residual_z_score:.4f}",
        )

        return PCAProjection(
            principal_components=principal_components,
            z_scores=z_scores,
            max_z_score=max_z_score,
            dominant_component_idx=dominant_idx,
            residuals=residuals,
            residual_z_scores=residual_z_scores,
            max_residual_z_score=max_residual_z_score,
        )

    # ========================================================================
    # Entry Logic
    # ========================================================================

    async def _manage_entries(
        self,
        projection: PCAProjection,
        prices: np.ndarray,
        n_active_positions: int,
    ) -> None:
        """Evaluate and potentially open new positions."""
        entry_criteria = self._should_open_position(
            projection, n_active_positions, prices
        )

        if entry_criteria is not None:
            await self.open_position(projection, prices, entry_criteria)
            await asyncio.sleep(1)  # Rate limiting

    def _should_open_position(
        self,
        projection: PCAProjection,
        n_active_positions: int,
        prices: np.ndarray,
    ) -> Optional[Dict]:
        """Determine if position should be opened.

        Entry criteria (ALL must be met):
        1. Any |PC z-score| > zscore_entry threshold
        2. Position count < max_positions
        3. Expected profit > commission + margin
        4. Statistics are fresh enough
        5. No single component is too dominant
        6. Correlation sufficient (from pre-computed stats)
        7. Variance explained sufficient (already validated at load time)

        Returns:
            Dict with entry details if all criteria met, None otherwise
        """
        # Criterion 1: Check z-score for signal
        if projection.max_z_score <= self.zscore_entry:
            return None  # Z-score not extreme enough

        # Criterion 2: Check position capacity
        if n_active_positions >= self.max_positions:
            return None

        # Criterion 3: Check profitability
        profit = self._calculate_expected_profit(
            projection.z_scores, projection.principal_components, prices
        )

        # Log entry evaluation
        self._log_throttled(
            "entry_eval",
            f"Entry eval: max_z={projection.max_z_score:.4f}, "
            f"exp_profit={profit.expected_profit_pct*100:.4f}%, "
            f"min_req={profit.min_required_pct*100:.4f}%, "
            f"profitable={profit.is_profitable}",
        )

        if not profit.is_profitable:
            return None

        # Criterion 4: Check statistics freshness
        if self.statistics is None:
            return None

        comp_date = datetime.fromisoformat(self.statistics.computation_date)
        age_days = (datetime.now(timezone.utc) - comp_date).days
        if age_days > self.max_stats_age_days:
            logger.warning(
                f"Statistics are {age_days} days old; consider updating before trading"
            )

        # Criterion 5: No single component dominates
        dominant_weight = abs(self.eigenvectors[:, projection.dominant_component_idx])
        if np.max(dominant_weight) > self.config.max_component_weight:
            return None

        # Criterion 6: Residuals not too large (model still valid)
        # If residuals are large, PCA model is breaking down
        max_residual_threshold = 2.0  # 2 sigma residual threshold
        if projection.max_residual_z_score > max_residual_threshold:
            self._log_throttled(
                "entry_eval",
                f"Residual check failed: max_residual_z={projection.max_residual_z_score:.4f} > {max_residual_threshold}",
            )
            return None

        # Criterion 7 & 8: Already validated at load time

        return {
            "dominant_component_idx": projection.dominant_component_idx,
            "z_scores": projection.z_scores.copy(),
            "principal_components": projection.principal_components.copy(),
            "prices": prices.copy(),
        }

    def _calculate_expected_profit(
        self,
        z_scores: np.ndarray,
        principal_components: np.ndarray,
        prices: np.ndarray,
    ) -> ProfitAnalysis:
        """Calculate expected profit from mean reversion.

        Logic:
        - Current dominant z-score
        - Expected exit z-score: zscore_exit
        - Z-score change: |z_score| - zscore_exit
        - PC profit: z_change × (PC std) [estimated from pre-computed stats]
        - Position value: sum of all asset prices (approx)
        - Profit %: pc_profit / position_value

        Commission:
        - 2*n_assets trades total: open & close each leg
        - Total commission: 2*n_assets × commission_rate
        """
        # Expected z-score change from entry to exit
        max_z = np.max(np.abs(z_scores))
        z_change = max_z - self.zscore_exit

        # Find dominant component for profit estimate
        dominant_idx = int(np.argmax(np.abs(z_scores)))
        dominant_pc_std = self.z_score_stats[f"pc_{dominant_idx+1}"].std

        # Estimate PC profit: z_change in std units × std of dominant PC
        # This gives expected change in the principal component value (in log-return space)
        pc_profit_estimate = z_change * dominant_pc_std

        # Use basket capital as position value (this is our total allocation)
        position_value = self.basket_capital_usd

        # Expected profit as percentage
        # Note: This is approximate - PC profit is in log-return space
        # For small returns, log-return ≈ simple return
        # The PC represents a weighted combination of asset returns,
        # so the profit estimate applies to the entire basket
        expected_profit_pct = pc_profit_estimate

        # Calculate commission cost weighted by actual leg allocation
        # Each leg is allocated proportionally to its eigenvector weight
        eigenvector = self.eigenvectors[:, dominant_idx]
        abs_weights = np.abs(eigenvector)
        total_abs_weight = np.sum(abs_weights)

        # Total commission is sum of commission on each leg (open + close)
        # commission_per_leg = (leg_allocation / basket_capital) * commission_rate * 2
        # Sum over all legs = sum(abs_weight/total_abs_weight * commission_rate * 2)
        #                   = (commission_rate * 2) * sum(abs_weight/total_abs_weight)
        #                   = (commission_rate * 2) * 1.0
        # But we need to count only non-negligible weights
        active_legs = np.sum(abs_weights > 1e-6)
        total_commission_pct = 2 * active_legs * self.commission_rate

        # Minimum required profit
        min_required_pct = total_commission_pct + self.min_profit_margin_pct

        return ProfitAnalysis(
            expected_profit_pct=expected_profit_pct,
            total_commission_pct=total_commission_pct,
            min_required_pct=min_required_pct,
            is_profitable=expected_profit_pct > min_required_pct,
        )

    # ========================================================================
    # Exit Logic
    # ========================================================================

    async def _manage_exits(
        self,
        projection: PCAProjection,
        active_positions: List[Position],
    ) -> None:
        """Evaluate and potentially close existing positions."""
        for position in active_positions:
            exit_reason = self._should_exit_position(projection, position)
            if exit_reason is not None:
                await self.close_position(position, reason=exit_reason)
                await asyncio.sleep(1)  # Rate limiting

    def _should_exit_position(
        self,
        projection: PCAProjection,
        position: Position,
    ) -> Optional[str]:
        """Determine if position should be exited.

        Exit criteria (any one triggers exit):
        1. All |PC z-scores| < zscore_exit (mean reversion)
        2. Holding period exceeded

        Returns:
            "MEAN_REVERSION" if all z-scores converged
            "TIMEOUT" if held too long
            None if should hold
        """
        # Holding time
        holding_period = (
            datetime.now(timezone.utc) - position.entry_time
        ).total_seconds()

        # Log evaluation
        self._log_throttled(
            "exit_eval",
            f"Exit eval for {position.id}: max_z={projection.max_z_score:.4f}, "
            f"holding={holding_period:.0f}s",
        )

        # Check exit criteria
        if projection.max_z_score < self.zscore_exit:
            return "MEAN_REVERSION"

        if holding_period > self.max_holding_period:
            return "TIMEOUT"

        return None

    # ========================================================================
    # Position Management
    # ========================================================================

    async def open_position(
        self,
        projection: PCAProjection,
        prices: np.ndarray,
        entry_criteria: Dict,
    ) -> None:
        """Open new multivariate position with 3-10 legs.

        Hedge ratios are derived from eigenvector components.
        Position sizing allocates basket_capital_usd across all legs.
        """
        dominant_idx = entry_criteria["dominant_component_idx"]
        z_scores = entry_criteria["z_scores"]

        # Get hedge ratios from dominant eigenvector
        eigenvector = self.eigenvectors[:, dominant_idx]

        # Determine direction: long or short based on z-score sign
        # Mean-reversion logic:
        # - Positive z-score → PC too high (overvalued) → expect reversion DOWN → SHORT
        # - Negative z-score → PC too low (undervalued) → expect reversion UP → LONG
        z_dominant = z_scores[dominant_idx]
        if z_dominant > 0:
            # PC is overvalued (above mean) → short to profit from mean reversion
            direction = -1  # negative = short the eigenvector direction
        else:
            # PC is undervalued (below mean) → long to profit from mean reversion
            direction = 1  # positive = long the eigenvector direction

        # Build legs with hedge ratios and position sizing
        # Step 1: Calculate absolute weights for normalization
        abs_weights = np.abs(eigenvector)
        total_abs_weight = np.sum(abs_weights)

        if total_abs_weight < 1e-10:
            logger.warning("Eigenvector has zero total weight; cannot size position")
            return

        legs: List[TradeLeg] = []
        for i, asset in enumerate(self.assets):
            weight = abs(eigenvector[i])
            if weight < 1e-6:
                continue  # Skip negligible weights

            # Determine side based on direction and eigenvector sign
            # direction=-1 (short PC): positive eigenvector component -> SELL
            # direction=+1 (long PC): positive eigenvector component -> BUY
            side = "BUY" if (direction * eigenvector[i] > 0) else "SELL"

            leg = TradeLeg(
                symbol=asset,
                side=side,
                ratio=weight,  # Hedge ratio (weight in eigenvector)
                price=float(prices[i]),
                quantity=float(quantity),
            )
            legs.append(leg)

        if not legs:
            logger.warning("No valid legs generated for position; skipping")
            return

        # Create signal
        signal = Signal(
            id=str(uuid4()),
            strategy=self.strategy_name,
            signal_type="OPEN",
            legs=legs,
            confidence=min(
                1.0, abs(z_dominant) / (2.0 * self.zscore_entry)
            ),  # Normalized by entry threshold
            metadata={
                "pca_stats_id": self.pca_stats_id,
                "dominant_component": dominant_idx,
                "z_scores": z_scores.tolist(),
                "principal_components": entry_criteria["principal_components"].tolist(),
                "eigenvector_weights": eigenvector.tolist(),
                "basket_capital_usd": self.basket_capital_usd,
                "n_legs": len(legs),
            },
        )

        # Publish signal
        if self.publisher:
            await self.publisher.publish(
                f"signals:{self.strategy_name}", signal.model_dump_json()
            )

        # Record signal metric
        trading_signal_count.labels(
            strategy=self.strategy_name, signal_type="OPEN"
        ).inc()

        logger.info(
            f"Opened position {signal.id}: {len(legs)} legs, "
            f"dominant_pc={dominant_idx}, z={z_dominant:.4f}, "
            f"confidence={signal.confidence:.2f}"
        )

    async def close_position(
        self,
        position: Position,
        reason: str = "UNKNOWN",
    ) -> None:
        """Close existing multivariate position."""
        signal = Signal(
            id=str(uuid4()),
            strategy=self.strategy_name,
            signal_type="CLOSE",
            legs=[
                TradeLeg(
                    symbol=leg.symbol,
                    side="SELL" if leg.side == "LONG" else "BUY",
                    ratio=1.0,
                    price=0.0,  # Will be filled by execution engine
                )
                for leg in position.legs
            ],
            confidence=1.0,
            metadata={"position_id": position.id, "close_reason": reason},
        )

        # Publish signal
        if self.publisher:
            await self.publisher.publish(
                f"signals:{self.strategy_name}", signal.model_dump_json()
            )

        # Record signal metric
        trading_signal_count.labels(
            strategy=self.strategy_name, signal_type="CLOSE"
        ).inc()

        logger.info(
            f"Closed position {position.id}: {len(position.legs)} legs, reason={reason}"
        )

    # ========================================================================
    # Utilities
    # ========================================================================

    def _log_throttled(self, key: str, message: str) -> None:
        """Log message if enough time has passed since last log of this type."""
        now = time.time()
        if now - self.last_log_time[key] >= self.log_interval:
            logger.info(message)
            self.last_log_time[key] = now
