"""Sensitivity analysis for optimization parameters.

Responsibilities:
- Analyze 1D parameter sensitivity (single parameter impact on metrics)
- Analyze 2D parameter interactions (pairwise parameter effects)
- Perform Monte Carlo robustness analysis
- Calculate statistical robustness scores

Per docs/design_t011_parameter_optimization.md §4.3
"""

from typing import Dict, List

import numpy as np

from src.optimization.results import (
    InteractionResult,
    MonteCarloResult,
    OptimizationResult,
    SensitivityResult,
)
from src.utils.logging import logger


class SensitivityAnalyzer:
    """Analyzes parameter sensitivity and robustness of optimization results."""

    def __init__(self, results: List[OptimizationResult]):
        """Initialize analyzer with optimization results.

        Args:
            results: List of OptimizationResult from grid/random search
        """
        self.results = [r for r in results if r.is_valid()]
        if not self.results:
            raise ValueError("No valid optimization results provided")

        logger.info(
            f"SensitivityAnalyzer initialized with {len(self.results)} valid results"
        )

    def analyze_1d_sensitivity(
        self,
        parameter_name: str,
        metric_name: str = "sharpe_ratio",
        smoothing_window: int = 3,
    ) -> SensitivityResult:
        """Analyze 1D sensitivity: how does one parameter affect a metric?

        Args:
            parameter_name: Name of parameter to analyze (e.g., "zscore_entry")
            metric_name: Name of metric to analyze (e.g., "sharpe_ratio")
            smoothing_window: Window size for moving average smoothing

        Returns:
            SensitivityResult with 1D sensitivity curve

        Raises:
            ValueError: If parameter_name or metric_name not found
        """
        # Validate inputs
        if not self.results:
            raise ValueError("No results available for analysis")

        # Extract parameter and metric values
        param_values = []
        metric_values = []

        for result in self.results:
            if parameter_name not in result.parameters:
                raise ValueError(
                    f"Parameter '{parameter_name}' not found in results. "
                    f"Available: {list(result.parameters.keys())}"
                )
            if not hasattr(result, metric_name):
                raise ValueError(
                    f"Metric '{metric_name}' not found in OptimizationResult. "
                    f"Available: sharpe_ratio, max_drawdown, win_rate, profit_factor, "
                    f"total_return, annual_return, sortino_ratio, calmar_ratio, recovery_factor"
                )

            param_values.append(result.parameters[parameter_name])
            metric_values.append(getattr(result, metric_name))

        # Sort by parameter value
        sorted_pairs = sorted(zip(param_values, metric_values))
        sorted_params = [p[0] for p in sorted_pairs]
        sorted_metrics = [p[1] for p in sorted_pairs]

        # Apply smoothing
        smoothed_metrics = self._apply_smoothing(sorted_metrics, smoothing_window)

        # Find optimal value
        optimal_idx = np.argmax(smoothed_metrics)
        optimal_param_value = sorted_params[optimal_idx]
        optimal_metric = smoothed_metrics[optimal_idx]

        # Calculate sensitivity slope (average change per unit)
        if len(sorted_params) > 1:
            param_range = max(sorted_params) - min(sorted_params)
            metric_range = max(smoothed_metrics) - min(smoothed_metrics)
            sensitivity_slope = metric_range / param_range if param_range > 0 else 0.0
        else:
            sensitivity_slope = 0.0

        # Check robustness: flat curve = insensitive = robust
        std_metrics = np.std(smoothed_metrics)
        mean_metrics = np.mean(smoothed_metrics)
        coefficient_of_variation = (
            std_metrics / abs(mean_metrics) if mean_metrics != 0 else 0
        )
        is_robust = bool(coefficient_of_variation < 0.1)  # CV < 10% = robust

        result = SensitivityResult(
            parameter_name=parameter_name,
            optimal_value=optimal_param_value,
            parameter_values=sorted_params,
            metric_name=metric_name,
            metric_values=smoothed_metrics,
            optimal_metric=optimal_metric,
            sensitivity_slope=sensitivity_slope,
            is_robust=is_robust,
        )

        logger.info(
            f"1D Sensitivity: {parameter_name} → {metric_name}, "
            f"optimal={optimal_param_value:.2f}, robust={is_robust}"
        )

        return result

    def analyze_2d_interaction(
        self,
        param1_name: str,
        param2_name: str,
        metric_name: str = "sharpe_ratio",
    ) -> InteractionResult:
        """Analyze 2D parameter interaction: how do two parameters jointly affect a metric?

        Args:
            param1_name: Name of first parameter
            param2_name: Name of second parameter
            metric_name: Name of metric to analyze

        Returns:
            InteractionResult with 2D heatmap

        Raises:
            ValueError: If parameters or metric not found
        """
        if not self.results:
            raise ValueError("No results available for analysis")

        # Extract unique parameter values
        param1_values = sorted(set(r.parameters[param1_name] for r in self.results))
        param2_values = sorted(set(r.parameters[param2_name] for r in self.results))

        if len(param1_values) < 2 or len(param2_values) < 2:
            raise ValueError(
                f"Insufficient unique values for {param1_name} or {param2_name}. "
                f"Need at least 2 unique values per parameter."
            )

        # Build heatmap: rows = param1, cols = param2
        heatmap = []
        for p1_val in param1_values:
            row = []
            for p2_val in param2_values:
                # Find result(s) with these parameter values
                matching = [
                    getattr(r, metric_name)
                    for r in self.results
                    if (
                        r.parameters[param1_name] == p1_val
                        and r.parameters[param2_name] == p2_val
                    )
                ]
                # Average if multiple matches (shouldn't happen in grid search)
                cell_value = np.mean(matching) if matching else np.nan
                row.append(cell_value)
            heatmap.append(row)

        heatmap_array = np.array(heatmap)

        # Find peak
        valid_mask = ~np.isnan(heatmap_array)
        if np.any(valid_mask):
            flat_idx = np.nanargmax(heatmap_array)
            peak_row, peak_col = np.unravel_index(flat_idx, heatmap_array.shape)
            peak_value = float(heatmap_array[peak_row, peak_col])
            peak_params = (param1_values[peak_row], param2_values[peak_col])
        else:
            peak_value = np.nan
            peak_params = (param1_values[0], param2_values[0])

        # Calculate correlation between (param1, param2) and metric
        valid_data = []
        for p1_val in param1_values:
            for p2_val in param2_values:
                matching = [
                    getattr(r, metric_name)
                    for r in self.results
                    if (
                        r.parameters[param1_name] == p1_val
                        and r.parameters[param2_name] == p2_val
                    )
                ]
                if matching:
                    valid_data.append((p1_val, p2_val, np.mean(matching)))

        if len(valid_data) > 2:
            p1_vals = np.array([d[0] for d in valid_data])
            metric_vals = np.array([d[2] for d in valid_data])
            correlation_p1 = float(np.corrcoef(p1_vals, metric_vals)[0, 1])
        else:
            correlation_p1 = 0.0

        result = InteractionResult(
            param1_name=param1_name,
            param2_name=param2_name,
            param1_values=param1_values,
            param2_values=param2_values,
            metric_name=metric_name,
            heatmap=heatmap,
            peak_value=peak_value,
            peak_params=peak_params,
            correlation=correlation_p1,
        )

        logger.info(
            f"2D Interaction: {param1_name} × {param2_name} → {metric_name}, "
            f"peak={peak_value:.2f} at {peak_params}"
        )

        return result

    def monte_carlo_robustness(
        self,
        optimal_params: Dict[str, float],
        n_samples: int = 1000,
        perturbation_std: float = 0.1,
    ) -> MonteCarloResult:
        """Analyze robustness via Monte Carlo: test perturbed parameters.

        For each of n_samples iterations:
        1. Perturb each parameter by Gaussian noise (std = perturbation_std)
        2. Find nearest matching result in optimization results
        3. Record metrics for perturbed parameter set

        Args:
            optimal_params: Parameters to perturb
            n_samples: Number of Monte Carlo samples
            perturbation_std: Standard deviation of Gaussian perturbations (as % of range)

        Returns:
            MonteCarloResult with robustness statistics
        """
        if not self.results:
            raise ValueError("No results available for analysis")

        # Build parameter ranges from results
        param_ranges = {}
        for result in self.results:
            for param_name, param_value in result.parameters.items():
                if param_name not in param_ranges:
                    param_ranges[param_name] = [param_value, param_value]
                else:
                    param_ranges[param_name][0] = min(
                        param_ranges[param_name][0], param_value
                    )
                    param_ranges[param_name][1] = max(
                        param_ranges[param_name][1], param_value
                    )

        # Generate perturbed parameter sets
        perturbed_sharpes = []
        perturbed_drawdowns = []
        perturbed_returns = []

        for _ in range(n_samples):
            # Perturb each parameter
            perturbed = {}
            for param_name, param_value in optimal_params.items():
                param_range = param_ranges[param_name][1] - param_ranges[param_name][0]
                noise = np.random.normal(0, perturbation_std * param_range)
                perturbed_value = param_value + noise
                perturbed[param_name] = float(
                    np.clip(
                        perturbed_value,
                        param_ranges[param_name][0],
                        param_ranges[param_name][1],
                    )
                )

            # Find nearest result in optimization results
            best_dist = float("inf")
            nearest_result = None
            for result in self.results:
                # Calculate Euclidean distance in parameter space
                dist = sum(
                    (result.parameters.get(p, 0) - perturbed.get(p, 0)) ** 2
                    for p in perturbed.keys()
                )
                if dist < best_dist:
                    best_dist = dist
                    nearest_result = result

            if nearest_result:
                perturbed_sharpes.append(nearest_result.sharpe_ratio)
                perturbed_drawdowns.append(nearest_result.max_drawdown)
                perturbed_returns.append(nearest_result.total_return)

        # Calculate statistics
        if perturbed_sharpes:
            perturbed_sharpes = np.array(perturbed_sharpes)
            perturbed_drawdowns = np.array(perturbed_drawdowns)

            mean_sharpe = float(np.mean(perturbed_sharpes))
            std_sharpe = float(np.std(perturbed_sharpes))
            p5_sharpe = float(np.percentile(perturbed_sharpes, 5))
            p25_sharpe = float(np.percentile(perturbed_sharpes, 25))
            p50_sharpe = float(np.percentile(perturbed_sharpes, 50))
            p75_sharpe = float(np.percentile(perturbed_sharpes, 75))
            p95_sharpe = float(np.percentile(perturbed_sharpes, 95))

            mean_drawdown = float(np.mean(perturbed_drawdowns))
            std_drawdown = float(np.std(perturbed_drawdowns))

            # Robustness score: higher = more robust
            # Score = mean / (std + epsilon) clamped to [0, 10]
            robustness_score = float(min(10.0, mean_sharpe / (std_sharpe + 0.1)))
        else:
            mean_sharpe = std_sharpe = 0.0
            p5_sharpe = p25_sharpe = p50_sharpe = p75_sharpe = p95_sharpe = 0.0
            mean_drawdown = std_drawdown = 0.0
            robustness_score = 0.0

        result = MonteCarloResult(
            optimal_params=optimal_params.copy(),
            n_samples=n_samples,
            perturbation_std=perturbation_std,
            perturbed_sharpes=list(perturbed_sharpes),
            perturbed_drawdowns=list(perturbed_drawdowns),
            perturbed_returns=list(perturbed_returns),
            mean_sharpe=mean_sharpe,
            std_sharpe=std_sharpe,
            p5_sharpe=p5_sharpe,
            p25_sharpe=p25_sharpe,
            p50_sharpe=p50_sharpe,
            p75_sharpe=p75_sharpe,
            p95_sharpe=p95_sharpe,
            mean_drawdown=mean_drawdown,
            std_drawdown=std_drawdown,
            robustness_score=robustness_score,
        )

        logger.info(
            f"Monte Carlo Robustness (n={n_samples}): "
            f"mean_sharpe={mean_sharpe:.2f}±{std_sharpe:.2f}, "
            f"robustness_score={robustness_score:.2f}"
        )

        return result

    @staticmethod
    def _apply_smoothing(values: List[float], window_size: int) -> np.ndarray:
        """Apply moving average smoothing to values.

        Args:
            values: List of values to smooth
            window_size: Size of moving average window

        Returns:
            Smoothed values as numpy array
        """
        if window_size <= 1 or len(values) <= 1:
            return np.array(values)

        # Ensure window size is odd and <= length
        window = min(window_size, len(values))
        if window % 2 == 0:
            window -= 1
        window = max(1, window)

        # Apply moving average
        if window == 1:
            return np.array(values)

        smoothed = np.convolve(values, np.ones(window) / window, mode="same")
        return smoothed
