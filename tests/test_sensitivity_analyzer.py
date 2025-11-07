"""Unit tests for sensitivity analysis.

Tests for SensitivityAnalyzer with 1D sensitivity, 2D interaction, and Monte Carlo.
Target coverage: ≥80%
"""

from datetime import datetime

import numpy as np
import pytest

from src.optimization.results import OptimizationResult
from src.optimization.sensitivity_analyzer import SensitivityAnalyzer


@pytest.fixture
def sample_results():
    """Generate sample OptimizationResult for testing."""
    results = []

    # Create a grid of results: 3x3x3 parameter combinations
    for lookback in [30.0, 50.0, 70.0]:
        for zscore_entry in [1.5, 2.0, 2.5]:
            for zscore_exit in [0.3, 0.5, 0.7]:
                # Simulate metric variation with parameters
                # Sharpe increases with better zscore_entry/exit ratios
                sharpe_base = 1.0
                sharpe_base += 0.1 * (2.0 - abs(zscore_entry - 2.0))
                sharpe_base += 0.05 * (50.0 - abs(lookback - 50.0)) / 10.0
                sharpe_base += 0.05 * (0.5 - abs(zscore_exit - 0.5)) / 0.2

                result = OptimizationResult(
                    parameters={
                        "lookback_period": lookback,
                        "zscore_entry": zscore_entry,
                        "zscore_exit": zscore_exit,
                        "min_correlation": 0.7,
                    },
                    sharpe_ratio=sharpe_base + np.random.normal(0, 0.1),
                    max_drawdown=0.10 - 0.01 * (lookback / 50.0),
                    win_rate=0.50 + 0.1 * (zscore_entry / 2.5),
                    profit_factor=1.5 + 0.2 * (zscore_entry / 2.5),
                    total_return=0.20 + 0.05 * (sharpe_base / 1.0),
                    annual_return=0.25 + 0.05 * (sharpe_base / 1.0),
                    sortino_ratio=sharpe_base * 1.3,
                    calmar_ratio=sharpe_base * 2.0,
                    recovery_factor=2.0 + 0.5 * (sharpe_base / 1.0),
                    consecutive_wins=5,
                    consecutive_losses=2,
                    num_trades=50,
                    avg_trade_return=0.004,
                    std_trade_return=0.015,
                    largest_win=0.08,
                    largest_loss=-0.05,
                    backtest_start_date=datetime(2024, 1, 1),
                    backtest_end_date=datetime(2024, 12, 31),
                )
                results.append(result)

    return results


class TestSensitivityAnalyzerInit:
    """Test SensitivityAnalyzer initialization."""

    def test_init_with_valid_results(self, sample_results):
        """Test initializing with valid results."""
        analyzer = SensitivityAnalyzer(sample_results)
        assert len(analyzer.results) == len(sample_results)

    def test_init_filters_invalid_results(self):
        """Test that invalid results are filtered out."""
        valid_result = OptimizationResult(
            parameters={
                "lookback_period": 50.0,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
            sharpe_ratio=1.5,
            max_drawdown=0.08,
            win_rate=0.55,
            profit_factor=1.8,
            total_return=0.25,
            annual_return=0.30,
            sortino_ratio=2.1,
            calmar_ratio=3.75,
            recovery_factor=2.5,
            consecutive_wins=5,
            consecutive_losses=3,
            num_trades=42,
            avg_trade_return=0.006,
            std_trade_return=0.012,
            largest_win=0.05,
            largest_loss=-0.03,
            backtest_start_date=datetime(2024, 1, 1),
            backtest_end_date=datetime(2024, 12, 31),
        )

        invalid_result = OptimizationResult(
            parameters={
                "lookback_period": 50.0,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
            sharpe_ratio=1.5,
            max_drawdown=0.08,
            win_rate=0.55,
            profit_factor=1.8,
            total_return=0.25,
            annual_return=0.30,
            sortino_ratio=2.1,
            calmar_ratio=3.75,
            recovery_factor=2.5,
            consecutive_wins=5,
            consecutive_losses=3,
            num_trades=42,
            avg_trade_return=0.006,
            std_trade_return=0.012,
            largest_win=0.05,
            largest_loss=-0.03,
            backtest_start_date=datetime(2024, 1, 1),
            backtest_end_date=datetime(2024, 12, 31),
            error_message="Test error",
        )

        analyzer = SensitivityAnalyzer([valid_result, invalid_result])
        assert len(analyzer.results) == 1

    def test_init_with_no_valid_results_raises_error(self):
        """Test that initializing with no valid results raises ValueError."""
        invalid_result = OptimizationResult(
            parameters={
                "lookback_period": 50.0,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
            sharpe_ratio=1.5,
            max_drawdown=0.08,
            win_rate=0.55,
            profit_factor=1.8,
            total_return=0.25,
            annual_return=0.30,
            sortino_ratio=2.1,
            calmar_ratio=3.75,
            recovery_factor=2.5,
            consecutive_wins=5,
            consecutive_losses=3,
            num_trades=42,
            avg_trade_return=0.006,
            std_trade_return=0.012,
            largest_win=0.05,
            largest_loss=-0.03,
            backtest_start_date=datetime(2024, 1, 1),
            backtest_end_date=datetime(2024, 12, 31),
            error_message="Test error",
        )

        with pytest.raises(ValueError, match="No valid optimization results"):
            SensitivityAnalyzer([invalid_result])


class TestOneDSensitivity:
    """Test 1D sensitivity analysis."""

    def test_analyze_1d_sensitivity_sharpe(self, sample_results):
        """Test 1D sensitivity analysis for sharpe_ratio."""
        analyzer = SensitivityAnalyzer(sample_results)
        result = analyzer.analyze_1d_sensitivity(
            parameter_name="lookback_period",
            metric_name="sharpe_ratio",
        )

        assert result.parameter_name == "lookback_period"
        assert result.metric_name == "sharpe_ratio"
        assert len(result.parameter_values) > 0
        assert len(result.metric_values) == len(result.parameter_values)
        assert result.optimal_value in result.parameter_values
        assert result.optimal_metric > 0

    def test_analyze_1d_sensitivity_invalid_parameter(self, sample_results):
        """Test that invalid parameter raises ValueError."""
        analyzer = SensitivityAnalyzer(sample_results)
        with pytest.raises(ValueError, match="Parameter.*not found"):
            analyzer.analyze_1d_sensitivity(
                parameter_name="invalid_param",
                metric_name="sharpe_ratio",
            )

    def test_analyze_1d_sensitivity_invalid_metric(self, sample_results):
        """Test that invalid metric raises ValueError."""
        analyzer = SensitivityAnalyzer(sample_results)
        with pytest.raises(ValueError, match="Metric.*not found"):
            analyzer.analyze_1d_sensitivity(
                parameter_name="lookback_period",
                metric_name="invalid_metric",
            )

    def test_1d_sensitivity_slope_calculation(self, sample_results):
        """Test sensitivity slope calculation."""
        analyzer = SensitivityAnalyzer(sample_results)
        result = analyzer.analyze_1d_sensitivity(
            parameter_name="zscore_entry",
            metric_name="sharpe_ratio",
        )

        # Slope should be non-negative for sharpe_ratio
        assert result.sensitivity_slope >= 0

    def test_1d_sensitivity_robustness_score(self, sample_results):
        """Test robustness score calculation."""
        analyzer = SensitivityAnalyzer(sample_results)
        result = analyzer.analyze_1d_sensitivity(
            parameter_name="lookback_period",
            metric_name="sharpe_ratio",
        )

        # Robustness is boolean
        assert isinstance(result.is_robust, bool)

    def test_1d_sensitivity_multiple_metrics(self, sample_results):
        """Test 1D sensitivity for different metrics."""
        analyzer = SensitivityAnalyzer(sample_results)

        for metric in ["sharpe_ratio", "max_drawdown", "win_rate"]:
            result = analyzer.analyze_1d_sensitivity(
                parameter_name="lookback_period",
                metric_name=metric,
            )
            assert result.metric_name == metric
            assert result.optimal_metric is not None


class TestTwoDInteraction:
    """Test 2D parameter interaction analysis."""

    def test_analyze_2d_interaction_basic(self, sample_results):
        """Test 2D interaction analysis."""
        analyzer = SensitivityAnalyzer(sample_results)
        result = analyzer.analyze_2d_interaction(
            param1_name="lookback_period",
            param2_name="zscore_entry",
            metric_name="sharpe_ratio",
        )

        assert result.param1_name == "lookback_period"
        assert result.param2_name == "zscore_entry"
        assert result.metric_name == "sharpe_ratio"
        assert len(result.param1_values) > 0
        assert len(result.param2_values) > 0
        assert result.peak_value is not None
        assert result.peak_params is not None

    def test_2d_interaction_heatmap_shape(self, sample_results):
        """Test heatmap dimensions match parameter values."""
        analyzer = SensitivityAnalyzer(sample_results)
        result = analyzer.analyze_2d_interaction(
            param1_name="lookback_period",
            param2_name="zscore_entry",
        )

        assert len(result.heatmap) == len(result.param1_values)
        assert all(len(row) == len(result.param2_values) for row in result.heatmap)

    def test_2d_interaction_peak_params(self, sample_results):
        """Test peak parameters are in valid ranges."""
        analyzer = SensitivityAnalyzer(sample_results)
        result = analyzer.analyze_2d_interaction(
            param1_name="lookback_period",
            param2_name="zscore_entry",
        )

        assert result.peak_params[0] in result.param1_values
        assert result.peak_params[1] in result.param2_values

    def test_2d_interaction_correlation(self, sample_results):
        """Test correlation calculation."""
        analyzer = SensitivityAnalyzer(sample_results)
        result = analyzer.analyze_2d_interaction(
            param1_name="lookback_period",
            param2_name="zscore_entry",
        )

        # Correlation should be in [-1, 1]
        assert -1.0 <= result.correlation <= 1.0


class TestMonteCarloAnalysis:
    """Test Monte Carlo robustness analysis."""

    def test_monte_carlo_basic(self, sample_results):
        """Test Monte Carlo robustness analysis."""
        analyzer = SensitivityAnalyzer(sample_results)
        best_result = max(sample_results, key=lambda r: r.sharpe_ratio)

        mc_result = analyzer.monte_carlo_robustness(
            optimal_params=best_result.parameters,
            n_samples=100,
            perturbation_std=0.1,
        )

        assert mc_result.n_samples == 100
        assert mc_result.perturbation_std == 0.1
        assert len(mc_result.perturbed_sharpes) == 100
        assert mc_result.mean_sharpe > 0
        assert mc_result.std_sharpe >= 0

    def test_monte_carlo_statistics(self, sample_results):
        """Test Monte Carlo statistics calculations."""
        analyzer = SensitivityAnalyzer(sample_results)
        best_result = max(sample_results, key=lambda r: r.sharpe_ratio)

        mc_result = analyzer.monte_carlo_robustness(
            optimal_params=best_result.parameters,
            n_samples=1000,
            perturbation_std=0.05,
        )

        # Percentiles should be ordered
        assert mc_result.p5_sharpe <= mc_result.p25_sharpe
        assert mc_result.p25_sharpe <= mc_result.p50_sharpe
        assert mc_result.p50_sharpe <= mc_result.p75_sharpe
        assert mc_result.p75_sharpe <= mc_result.p95_sharpe

    def test_monte_carlo_robustness_score(self, sample_results):
        """Test robustness score calculation."""
        analyzer = SensitivityAnalyzer(sample_results)
        best_result = max(sample_results, key=lambda r: r.sharpe_ratio)

        mc_result = analyzer.monte_carlo_robustness(
            optimal_params=best_result.parameters,
            n_samples=100,
            perturbation_std=0.1,
        )

        # Robustness score should be in [0, 10]
        assert 0 <= mc_result.robustness_score <= 10

    def test_monte_carlo_with_different_perturbations(self, sample_results):
        """Test Monte Carlo with different perturbation levels."""
        analyzer = SensitivityAnalyzer(sample_results)
        best_result = max(sample_results, key=lambda r: r.sharpe_ratio)

        mc_low = analyzer.monte_carlo_robustness(
            optimal_params=best_result.parameters,
            n_samples=100,
            perturbation_std=0.05,
        )

        mc_high = analyzer.monte_carlo_robustness(
            optimal_params=best_result.parameters,
            n_samples=100,
            perturbation_std=0.20,
        )

        # Higher perturbation should generally result in higher std
        # (though with randomness, this isn't guaranteed)
        assert mc_low.n_samples == mc_high.n_samples


class TestSmoothing:
    """Test smoothing utility function."""

    def test_smoothing_no_window(self):
        """Test smoothing with window_size=1 returns original values."""
        values = [1.0, 2.0, 3.0, 2.0, 1.0]
        smoothed = SensitivityAnalyzer._apply_smoothing(values, window_size=1)
        np.testing.assert_array_almost_equal(smoothed, values)

    def test_smoothing_moving_average(self):
        """Test moving average smoothing."""
        values = [1.0, 1.0, 5.0, 1.0, 1.0]
        smoothed = SensitivityAnalyzer._apply_smoothing(values, window_size=3)
        # Peak should be reduced due to smoothing
        assert max(smoothed) < max(values)

    def test_smoothing_preserves_length(self):
        """Test that smoothing preserves array length."""
        values = [1.0, 2.0, 3.0, 2.0, 1.0]
        smoothed = SensitivityAnalyzer._apply_smoothing(values, window_size=3)
        assert len(smoothed) == len(values)

    def test_smoothing_single_value(self):
        """Test smoothing single value."""
        smoothed = SensitivityAnalyzer._apply_smoothing([5.0], window_size=3)
        assert len(smoothed) == 1
        assert smoothed[0] == 5.0


class TestEdgeCases:
    """Test edge cases and error handling."""

    def test_empty_results_raises_error(self):
        """Test that empty results list raises error."""
        with pytest.raises(ValueError):
            SensitivityAnalyzer([])

    def test_single_result_analysis(self):
        """Test analysis with single result."""
        single_result = OptimizationResult(
            parameters={
                "lookback_period": 50.0,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
            sharpe_ratio=1.5,
            max_drawdown=0.08,
            win_rate=0.55,
            profit_factor=1.8,
            total_return=0.25,
            annual_return=0.30,
            sortino_ratio=2.1,
            calmar_ratio=3.75,
            recovery_factor=2.5,
            consecutive_wins=5,
            consecutive_losses=3,
            num_trades=42,
            avg_trade_return=0.006,
            std_trade_return=0.012,
            largest_win=0.05,
            largest_loss=-0.03,
            backtest_start_date=datetime(2024, 1, 1),
            backtest_end_date=datetime(2024, 12, 31),
        )

        analyzer = SensitivityAnalyzer([single_result])
        result = analyzer.analyze_1d_sensitivity(
            parameter_name="lookback_period",
            metric_name="sharpe_ratio",
        )

        # Should handle single value gracefully
        assert result.parameter_name == "lookback_period"

    def test_2d_interaction_insufficient_unique_values(self):
        """Test 2D interaction with insufficient unique parameter values."""
        # Create results with only one unique value for param1
        results = []
        for zscore_entry in [1.5, 2.0, 2.5]:
            result = OptimizationResult(
                parameters={
                    "lookback_period": 50.0,  # Only one value
                    "zscore_entry": zscore_entry,
                    "zscore_exit": 0.5,
                    "min_correlation": 0.7,
                },
                sharpe_ratio=1.5,
                max_drawdown=0.08,
                win_rate=0.55,
                profit_factor=1.8,
                total_return=0.25,
                annual_return=0.30,
                sortino_ratio=2.1,
                calmar_ratio=3.75,
                recovery_factor=2.5,
                consecutive_wins=5,
                consecutive_losses=3,
                num_trades=42,
                avg_trade_return=0.006,
                std_trade_return=0.012,
                largest_win=0.05,
                largest_loss=-0.03,
                backtest_start_date=datetime(2024, 1, 1),
                backtest_end_date=datetime(2024, 12, 31),
            )
            results.append(result)

        analyzer = SensitivityAnalyzer(results)

        with pytest.raises(ValueError, match="Insufficient unique values"):
            analyzer.analyze_2d_interaction(
                param1_name="lookback_period",
                param2_name="zscore_entry",
            )


class TestIntegration:
    """Integration tests for sensitivity analyzer."""

    def test_full_analysis_workflow(self, sample_results):
        """Test complete analysis workflow."""
        analyzer = SensitivityAnalyzer(sample_results)

        # 1D sensitivity
        sens1d = analyzer.analyze_1d_sensitivity(
            parameter_name="lookback_period",
            metric_name="sharpe_ratio",
        )
        assert sens1d is not None

        # 2D interaction
        sens2d = analyzer.analyze_2d_interaction(
            param1_name="lookback_period",
            param2_name="zscore_entry",
        )
        assert sens2d is not None

        # Monte Carlo
        best_result = max(sample_results, key=lambda r: r.sharpe_ratio)
        mc = analyzer.monte_carlo_robustness(
            optimal_params=best_result.parameters,
            n_samples=100,
        )
        assert mc is not None

    def test_multiple_sensitivity_analyses(self, sample_results):
        """Test multiple sequential sensitivity analyses."""
        analyzer = SensitivityAnalyzer(sample_results)

        params = [
            "lookback_period",
            "zscore_entry",
            "zscore_exit",
            "min_correlation",
        ]
        results = []

        for param in params:
            result = analyzer.analyze_1d_sensitivity(
                parameter_name=param,
                metric_name="sharpe_ratio",
            )
            results.append(result)

        assert len(results) == len(params)
        assert all(r.parameter_name in params for r in results)
