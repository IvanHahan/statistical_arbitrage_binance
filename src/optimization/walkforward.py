"""Walk-forward optimization for time-series validation of parameters.

Responsibilities:
- Split historical data into training and testing periods
- Optimize parameters on training data
- Test on hold-out test data
- Detect overfitting (in-sample >> out-of-sample)
- Compare parameter sets across folds

Per docs/design_t011_parameter_optimization.md §5.3
"""

from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple


from src.optimization.orchestrator import BacktestOrchestrator
from src.optimization.parameter_space import ParameterSpace
from src.optimization.results import (
    WalkForwardFoldResult,
    WalkForwardReport,
)
from src.utils.logging import logger


class WalkForwardOptimizer:
    """Implements walk-forward optimization for robust parameter validation.

    Methodology:
    1. Split historical data into expanding training windows and testing windows
    2. For each fold:
       - Optimize parameters on training data
       - Test optimized parameters on test data (out-of-sample)
       - Record in-sample and out-of-sample metrics
    3. Compare results across folds to detect overfitting
    4. Recommend parameters with best out-of-sample performance

    Configuration:
    - training_window_days: Size of training period (e.g., 90 days)
    - testing_window_days: Size of testing period (e.g., 30 days)
    - rebalance_period_days: Interval between fold rebalancing
    """

    def __init__(
        self,
        train_window_days: int = 90,
        test_window_days: int = 30,
        rebalance_period_days: int = 30,
    ):
        """Initialize walk-forward optimizer.

        Args:
            train_window_days: Training period length in days
            test_window_days: Testing period length in days
            rebalance_period_days: Interval between fold shifts
        """
        if train_window_days <= 0 or test_window_days <= 0:
            raise ValueError("Window sizes must be positive")

        self.train_window_days = train_window_days
        self.test_window_days = test_window_days
        self.rebalance_period_days = rebalance_period_days

        logger.info(
            f"WalkForwardOptimizer initialized: "
            f"train={train_window_days}d, test={test_window_days}d, "
            f"rebalance={rebalance_period_days}d"
        )

    def generate_folds(
        self, start_date: datetime, end_date: datetime
    ) -> List[Tuple[datetime, datetime, datetime, datetime]]:
        """Generate walk-forward fold definitions.

        Returns:
            List of (train_start, train_end, test_start, test_end) tuples
        """
        folds = []

        train_start = start_date
        train_end = train_start + timedelta(days=self.train_window_days)
        test_start = train_end
        test_end = test_start + timedelta(days=self.test_window_days)

        while test_end <= end_date:
            folds.append((train_start, train_end, test_start, test_end))

            # Shift window forward by rebalance period
            train_start += timedelta(days=self.rebalance_period_days)
            train_end = train_start + timedelta(days=self.train_window_days)
            test_start = train_end
            test_end = test_start + timedelta(days=self.test_window_days)

        logger.info(f"Generated {len(folds)} walk-forward folds")
        return folds

    async def run_walkforward(
        self,
        parameter_space: ParameterSpace,
        pair: Tuple[str, str],
        start_date: datetime,
        end_date: datetime,
        search_method: str = "random",
        n_samples: Optional[int] = 100,
        initial_balance: float = 10000.0,
        position_size_pct: float = 0.5,
    ) -> WalkForwardReport:
        """Execute walk-forward optimization.

        Generates folds, optimizes on training data, tests on validation data.

        Args:
            parameter_space: ParameterSpace object with parameter ranges
            pair: Trading pair tuple
            start_date: Overall backtest start date
            end_date: Overall backtest end date
            search_method: "grid" or "random"
            n_samples: Number of samples for random search (None for grid)
            initial_balance: Starting capital
            position_size_pct: Position size percentage

        Returns:
            WalkForwardReport with results from all folds
        """
        logger.info(
            f"Starting walk-forward optimization: "
            f"{search_method} search over {end_date - start_date}"
        )

        # Generate folds
        folds = self.generate_folds(start_date, end_date)
        if not folds:
            raise ValueError("No folds generated - date range too small")

        report = WalkForwardReport(
            train_window_days=self.train_window_days,
            test_window_days=self.test_window_days,
            search_method=search_method,
            n_samples=n_samples,
        )

        # Process each fold
        for fold_idx, (train_start, train_end, test_start, test_end) in enumerate(
            folds
        ):
            logger.info(
                f"Processing fold {fold_idx + 1}/{len(folds)}: "
                f"train=[{train_start.date()}, {train_end.date()}] "
                f"test=[{test_start.date()}, {test_end.date()}]"
            )

            # Generate parameters
            if search_method == "grid":
                params_list = parameter_space.generate_grid()
            elif search_method == "random":
                params_list = parameter_space.generate_random(n_samples or 100)
            else:
                raise ValueError(f"Unknown search method: {search_method}")

            # Run in-sample (training) backtests
            orchestrator = BacktestOrchestrator(max_concurrent=4)
            is_results = await orchestrator.run_backtest_set(
                params_list,
                pair,
                train_start,
                train_end,
                initial_balance,
                position_size_pct,
            )

            # Find best in-sample parameter set
            valid_is_results = [r for r in is_results if r.is_valid()]
            if not valid_is_results:
                logger.warning(f"Fold {fold_idx}: No valid in-sample results")
                continue

            best_is_result = max(valid_is_results, key=lambda r: r.sharpe_ratio)
            best_is_params = best_is_result.parameters

            logger.info(
                f"Fold {fold_idx}: Best in-sample params "
                f"sharpe={best_is_result.sharpe_ratio:.2f}"
            )

            # Run out-of-sample (testing) backtest with best in-sample params
            os_result = await orchestrator.run_parameter_set(
                best_is_params,
                pair,
                test_start,
                test_end,
                initial_balance,
                position_size_pct,
            )

            # Calculate overfitting ratio
            if os_result.sharpe_ratio > 0.01:  # Avoid division issues
                overfit_ratio = best_is_result.sharpe_ratio / os_result.sharpe_ratio
            else:
                overfit_ratio = float("inf")

            # Create fold result
            fold_result = WalkForwardFoldResult(
                fold_number=fold_idx,
                train_start=train_start,
                train_end=train_end,
                test_start=test_start,
                test_end=test_end,
                is_optimal_params=best_is_params,
                is_optimal_sharpe=best_is_result.sharpe_ratio,
                is_optimal_metrics={
                    "max_drawdown": best_is_result.max_drawdown,
                    "win_rate": best_is_result.win_rate,
                    "profit_factor": best_is_result.profit_factor,
                    "total_return": best_is_result.total_return,
                    "num_trades": best_is_result.num_trades,
                },
                os_optimal_sharpe=os_result.sharpe_ratio,
                os_optimal_metrics={
                    "max_drawdown": os_result.max_drawdown,
                    "win_rate": os_result.win_rate,
                    "profit_factor": os_result.profit_factor,
                    "total_return": os_result.total_return,
                    "num_trades": os_result.num_trades,
                },
                os_overfit_ratio=overfit_ratio,
                num_in_sample_backtests=len(is_results),
                num_out_of_sample_backtests=1,
            )

            report.add_fold(fold_result)

            logger.info(
                f"Fold {fold_idx}: In-sample Sharpe={best_is_result.sharpe_ratio:.2f}, "
                f"Out-of-sample Sharpe={os_result.sharpe_ratio:.2f}, "
                f"Overfit={overfit_ratio:.2f}x"
            )

        report.total_backtests = sum(
            f.num_in_sample_backtests + f.num_out_of_sample_backtests
            for f in report.folds
        )
        logger.info(
            f"Walk-forward completed: {len(report.folds)} folds, "
            f"{report.total_backtests} total backtests, "
            f"avg_os_sharpe={report.avg_os_sharpe:.2f}"
        )

        return report

    def detect_overfitting(
        self, report: WalkForwardReport, threshold: float = 1.3
    ) -> Dict:
        """Detect overfitting indicators in walk-forward results.

        Overfitting detected when in-sample performance >> out-of-sample performance.

        Args:
            report: WalkForwardReport from run_walkforward()
            threshold: Overfitting ratio threshold (in_sample / out_of_sample)
                      Default: 1.3 means >30% degradation = overfitting

        Returns:
            Dict with overfitting analysis:
            - has_overfitting: bool
            - avg_overfit_ratio: float
            - folds_with_overfitting: list of fold numbers
            - severity: "low", "moderate", "high"
        """
        if not report.folds:
            return {"has_overfitting": False, "avg_overfit_ratio": 0.0}

        overfit_ratios = [f.os_overfit_ratio for f in report.folds]
        avg_ratio = sum(overfit_ratios) / len(overfit_ratios)

        overfit_folds = [
            f.fold_number for f in report.folds if f.os_overfit_ratio > threshold
        ]

        # Determine severity
        if avg_ratio < 1.1:
            severity = "low"
        elif avg_ratio < 1.5:
            severity = "moderate"
        else:
            severity = "high"

        analysis = {
            "has_overfitting": len(overfit_folds) > 0,
            "avg_overfit_ratio": avg_ratio,
            "folds_with_overfitting": overfit_folds,
            "severity": severity,
            "threshold": threshold,
            "overfit_ratios": overfit_ratios,
        }

        if analysis["has_overfitting"]:
            logger.warning(
                f"Overfitting detected: {len(overfit_folds)}/{len(report.folds)} folds "
                f"exceed threshold {threshold} (avg={avg_ratio:.2f})"
            )
        else:
            logger.info(
                f"No significant overfitting detected (avg ratio={avg_ratio:.2f})"
            )

        return analysis
