"""Result data structures for optimization runs.

Responsibilities:
- Define OptimizationResult for single backtest result
- Define WalkForwardReport for walk-forward validation results
- Define SensitivityResult for sensitivity analysis findings
- Support result aggregation and persistence

Per docs/design_t011_parameter_optimization.md §4
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Tuple


@dataclass
class OptimizationResult:
    """Result of a single backtest with a specific parameter set.

    Stores parameters, performance metrics, and metadata for later analysis.
    """

    # Parameter set tested
    parameters: Dict[str, float]

    # Performance metrics
    sharpe_ratio: float
    max_drawdown: float
    win_rate: float
    profit_factor: float
    total_return: float
    annual_return: float
    sortino_ratio: float
    calmar_ratio: float
    recovery_factor: float
    consecutive_wins: int
    consecutive_losses: int
    num_trades: int

    # Additional metrics
    avg_trade_return: float
    std_trade_return: float
    largest_win: float
    largest_loss: float

    # Metadata
    backtest_start_date: datetime
    backtest_end_date: datetime
    optimization_timestamp: datetime = field(default_factory=datetime.utcnow)
    error_message: Optional[str] = None  # Non-None if backtest failed

    def is_valid(self) -> bool:
        """Check if result is valid (no errors, reasonable metrics)."""
        if self.error_message is not None:
            return False
        # Basic sanity checks
        if not (-1.0 <= self.total_return <= 100.0):  # Unrealistic returns
            return False
        if self.num_trades < 0:
            return False
        return True

    def __repr__(self) -> str:
        """String representation."""
        return (
            f"OptimizationResult(params={self.parameters}, "
            f"sharpe={self.sharpe_ratio:.2f}, "
            f"return={self.total_return:.2%}, "
            f"trades={self.num_trades})"
        )


@dataclass
class WalkForwardFoldResult:
    """Result of a single walk-forward fold (in-sample optimization + out-of-sample test)."""

    # Fold metadata
    fold_number: int
    train_start: datetime
    train_end: datetime
    test_start: datetime
    test_end: datetime

    # In-sample (training) results
    is_optimal_params: Dict[str, float]
    is_optimal_sharpe: float
    is_optimal_metrics: Dict[str, float]  # All metrics for best in-sample param set

    # Out-of-sample (testing) results
    os_optimal_sharpe: float
    os_optimal_metrics: Dict[str, float]
    os_overfit_ratio: float  # in_sample_sharpe / out_of_sample_sharpe

    # Validation
    num_in_sample_backtests: int
    num_out_of_sample_backtests: int

    def __repr__(self) -> str:
        """String representation."""
        return (
            f"WalkForwardFold({self.fold_number}) "
            f"IS_Sharpe={self.is_optimal_sharpe:.2f} "
            f"OS_Sharpe={self.os_optimal_sharpe:.2f} "
            f"Overfit={self.os_overfit_ratio:.2f}x"
        )


@dataclass
class WalkForwardReport:
    """Complete walk-forward optimization results.

    Contains results for all folds and aggregate statistics.
    """

    # Configuration
    train_window_days: int
    test_window_days: int
    search_method: str  # "grid" or "random"
    n_samples: Optional[int]  # For random search

    # Individual fold results
    folds: List[WalkForwardFoldResult] = field(default_factory=list)

    # Aggregate statistics (across all folds)
    avg_is_sharpe: float = 0.0  # Average in-sample Sharpe
    avg_os_sharpe: float = 0.0  # Average out-of-sample Sharpe
    avg_overfit_ratio: float = 0.0  # Average overfitting ratio
    best_os_sharpe: float = 0.0  # Best out-of-sample Sharpe across all folds
    best_os_params: Dict[str, float] = field(
        default_factory=dict
    )  # Params for best OOS
    best_os_fold: int = -1  # Fold number with best OOS Sharpe

    # Metadata
    analysis_timestamp: datetime = field(default_factory=datetime.utcnow)
    total_backtests: int = 0
    total_runtime_seconds: float = 0.0

    def add_fold(self, fold: WalkForwardFoldResult) -> None:
        """Add a fold result and update aggregates."""
        self.folds.append(fold)
        self._update_aggregates()

    def _update_aggregates(self) -> None:
        """Recalculate aggregate statistics."""
        if not self.folds:
            return

        is_sharpes = [f.is_optimal_sharpe for f in self.folds]
        os_sharpes = [f.os_optimal_sharpe for f in self.folds]
        overfit_ratios = [f.os_overfit_ratio for f in self.folds]

        self.avg_is_sharpe = sum(is_sharpes) / len(is_sharpes)
        self.avg_os_sharpe = sum(os_sharpes) / len(os_sharpes)
        self.avg_overfit_ratio = sum(overfit_ratios) / len(overfit_ratios)

        # Find best out-of-sample result
        best_idx = os_sharpes.index(max(os_sharpes))
        best_fold = self.folds[best_idx]
        self.best_os_sharpe = best_fold.os_optimal_sharpe
        self.best_os_params = best_fold.is_optimal_params.copy()
        self.best_os_fold = best_fold.fold_number

    def __repr__(self) -> str:
        """String representation."""
        return (
            f"WalkForwardReport({len(self.folds)} folds) "
            f"Avg_OOS_Sharpe={self.avg_os_sharpe:.2f} "
            f"Avg_Overfit={self.avg_overfit_ratio:.2f}x"
        )


@dataclass
class SensitivityResult:
    """Result of sensitivity analysis for a single parameter.

    Contains 1D sensitivity curve (parameter value → metric value).
    """

    parameter_name: str
    optimal_value: float
    parameter_values: List[float]  # Sorted values used in sensitivity curve
    metric_name: str  # e.g., "sharpe_ratio", "max_drawdown"
    metric_values: List[float]  # Corresponding metric values

    # Statistics
    optimal_metric: float  # Metric at optimal_value
    sensitivity_slope: float  # Average change in metric per parameter unit
    is_robust: bool  # True if flat curve (insensitive to parameter), False if peaked

    def __repr__(self) -> str:
        """String representation."""
        return (
            f"SensitivityResult({self.parameter_name}) "
            f"{self.metric_name}={self.optimal_metric:.2f} "
            f"robust={self.is_robust}"
        )


@dataclass
class InteractionResult:
    """Result of 2D parameter interaction analysis.

    Contains heatmap data showing how pairs of parameters jointly affect metrics.
    """

    param1_name: str
    param2_name: str
    param1_values: List[float]
    param2_values: List[float]
    metric_name: str

    # Heatmap data (2D array)
    # Shape: (len(param1_values), len(param2_values))
    heatmap: List[List[float]]

    # Statistics
    peak_value: float  # Max metric value in heatmap
    peak_params: Tuple[float, float]  # (param1_value, param2_value) at peak
    correlation: float  # Correlation between parameters and metric (-1 to 1)

    def __repr__(self) -> str:
        """String representation."""
        return (
            f"InteractionResult({self.param1_name} vs {self.param2_name}) "
            f"peak_{self.metric_name}={self.peak_value:.2f}"
        )


@dataclass
class MonteCarloResult:
    """Result of Monte Carlo robustness analysis.

    Tests how robust optimal parameters are to perturbations.
    """

    optimal_params: Dict[str, float]
    n_samples: int
    perturbation_std: float  # Standard deviation of Gaussian perturbations

    # Results from perturbed parameters
    perturbed_sharpes: List[float]
    perturbed_drawdowns: List[float]
    perturbed_returns: List[float]

    # Statistics
    mean_sharpe: float
    std_sharpe: float
    p5_sharpe: float  # 5th percentile
    p25_sharpe: float  # 25th percentile
    p50_sharpe: float  # 50th percentile (median)
    p75_sharpe: float  # 75th percentile
    p95_sharpe: float  # 95th percentile

    mean_drawdown: float
    std_drawdown: float

    robustness_score: float  # Higher = more robust (low std / mean)

    def __repr__(self) -> str:
        """String representation."""
        return (
            f"MonteCarloResult(n={self.n_samples}, perturbation_std={self.perturbation_std}) "
            f"mean_sharpe={self.mean_sharpe:.2f}±{self.std_sharpe:.2f} "
            f"robustness={self.robustness_score:.2f}"
        )
