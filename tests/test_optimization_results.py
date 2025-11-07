"""Unit tests for optimization results data structures.

Tests for OptimizationResult, WalkForwardReport, SensitivityResult, and other result classes.
Target coverage: ≥80%
"""

from datetime import datetime, timedelta

import pytest

from src.optimization.results import (
    InteractionResult,
    MonteCarloResult,
    OptimizationResult,
    SensitivityResult,
    WalkForwardFoldResult,
    WalkForwardReport,
)


class TestOptimizationResult:
    """Test OptimizationResult data structure."""

    def test_optimization_result_creation(self):
        """Test creating a valid OptimizationResult."""
        params = {
            "lookback_period": 50.0,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        }
        result = OptimizationResult(
            parameters=params,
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
            backtest_start_date=datetime(2025, 1, 1),
            backtest_end_date=datetime(2025, 6, 30),
        )

        assert result.sharpe_ratio == 1.5
        assert result.num_trades == 42
        assert result.is_valid() is True

    def test_optimization_result_is_valid(self):
        """Test is_valid() for valid result."""
        result = OptimizationResult(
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
            backtest_start_date=datetime(2025, 1, 1),
            backtest_end_date=datetime(2025, 6, 30),
        )
        assert result.is_valid() is True

    def test_optimization_result_with_error(self):
        """Test is_valid() for result with error."""
        result = OptimizationResult(
            parameters={},
            sharpe_ratio=0.0,
            max_drawdown=0.0,
            win_rate=0.0,
            profit_factor=0.0,
            total_return=0.0,
            annual_return=0.0,
            sortino_ratio=0.0,
            calmar_ratio=0.0,
            recovery_factor=0.0,
            consecutive_wins=0,
            consecutive_losses=0,
            num_trades=0,
            avg_trade_return=0.0,
            std_trade_return=0.0,
            largest_win=0.0,
            largest_loss=0.0,
            backtest_start_date=datetime(2025, 1, 1),
            backtest_end_date=datetime(2025, 6, 30),
            error_message="Test error",
        )
        assert result.is_valid() is False

    def test_optimization_result_unrealistic_return(self):
        """Test is_valid() rejects unrealistic returns."""
        result = OptimizationResult(
            parameters={},
            sharpe_ratio=0.0,
            max_drawdown=0.0,
            win_rate=0.0,
            profit_factor=0.0,
            total_return=500.0,  # Unrealistic (50000% return)
            annual_return=0.0,
            sortino_ratio=0.0,
            calmar_ratio=0.0,
            recovery_factor=0.0,
            consecutive_wins=0,
            consecutive_losses=0,
            num_trades=0,
            avg_trade_return=0.0,
            std_trade_return=0.0,
            largest_win=0.0,
            largest_loss=0.0,
            backtest_start_date=datetime(2025, 1, 1),
            backtest_end_date=datetime(2025, 6, 30),
        )
        assert result.is_valid() is False

    def test_optimization_result_repr(self):
        """Test string representation."""
        result = OptimizationResult(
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
            backtest_start_date=datetime(2025, 1, 1),
            backtest_end_date=datetime(2025, 6, 30),
        )
        repr_str = repr(result)
        assert "sharpe=1.50" in repr_str
        assert "trades=42" in repr_str


class TestWalkForwardFoldResult:
    """Test WalkForwardFoldResult data structure."""

    def test_walkforward_fold_result_creation(self):
        """Test creating a WalkForwardFoldResult."""
        fold = WalkForwardFoldResult(
            fold_number=0,
            train_start=datetime(2025, 1, 1),
            train_end=datetime(2025, 4, 1),
            test_start=datetime(2025, 4, 1),
            test_end=datetime(2025, 5, 1),
            is_optimal_params={
                "lookback_period": 50.0,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
            is_optimal_sharpe=1.5,
            is_optimal_metrics={
                "max_drawdown": 0.08,
                "win_rate": 0.55,
                "profit_factor": 1.8,
                "total_return": 0.25,
                "num_trades": 42,
            },
            os_optimal_sharpe=1.2,
            os_optimal_metrics={
                "max_drawdown": 0.10,
                "win_rate": 0.52,
                "profit_factor": 1.6,
                "total_return": 0.18,
                "num_trades": 25,
            },
            os_overfit_ratio=1.25,
            num_in_sample_backtests=100,
            num_out_of_sample_backtests=1,
        )

        assert fold.fold_number == 0
        assert fold.is_optimal_sharpe == 1.5
        assert fold.os_optimal_sharpe == 1.2
        assert fold.os_overfit_ratio == 1.25

    def test_walkforward_fold_result_repr(self):
        """Test string representation."""
        fold = WalkForwardFoldResult(
            fold_number=1,
            train_start=datetime(2025, 1, 1),
            train_end=datetime(2025, 4, 1),
            test_start=datetime(2025, 4, 1),
            test_end=datetime(2025, 5, 1),
            is_optimal_params={},
            is_optimal_sharpe=1.5,
            is_optimal_metrics={},
            os_optimal_sharpe=1.2,
            os_optimal_metrics={},
            os_overfit_ratio=1.25,
            num_in_sample_backtests=100,
            num_out_of_sample_backtests=1,
        )
        repr_str = repr(fold)
        assert "IS_Sharpe=1.50" in repr_str
        assert "OS_Sharpe=1.20" in repr_str
        assert "Overfit=1.25" in repr_str


class TestWalkForwardReport:
    """Test WalkForwardReport aggregation."""

    def test_walkforward_report_creation(self):
        """Test creating a WalkForwardReport."""
        report = WalkForwardReport(
            train_window_days=90,
            test_window_days=30,
            search_method="random",
            n_samples=100,
        )

        assert report.train_window_days == 90
        assert report.test_window_days == 30
        assert len(report.folds) == 0

    def test_walkforward_report_add_fold(self):
        """Test adding folds and aggregation."""
        report = WalkForwardReport(
            train_window_days=90,
            test_window_days=30,
            search_method="grid",
            n_samples=None,
        )

        fold1 = WalkForwardFoldResult(
            fold_number=0,
            train_start=datetime(2025, 1, 1),
            train_end=datetime(2025, 4, 1),
            test_start=datetime(2025, 4, 1),
            test_end=datetime(2025, 5, 1),
            is_optimal_params={},
            is_optimal_sharpe=1.5,
            is_optimal_metrics={},
            os_optimal_sharpe=1.2,
            os_optimal_metrics={},
            os_overfit_ratio=1.25,
            num_in_sample_backtests=100,
            num_out_of_sample_backtests=1,
        )

        fold2 = WalkForwardFoldResult(
            fold_number=1,
            train_start=datetime(2025, 4, 1),
            train_end=datetime(2025, 7, 1),
            test_start=datetime(2025, 7, 1),
            test_end=datetime(2025, 8, 1),
            is_optimal_params={},
            is_optimal_sharpe=1.6,
            is_optimal_metrics={},
            os_optimal_sharpe=1.3,
            os_optimal_metrics={},
            os_overfit_ratio=1.23,
            num_in_sample_backtests=100,
            num_out_of_sample_backtests=1,
        )

        report.add_fold(fold1)
        report.add_fold(fold2)

        assert len(report.folds) == 2
        assert report.avg_is_sharpe == pytest.approx((1.5 + 1.6) / 2)
        assert report.avg_os_sharpe == pytest.approx((1.2 + 1.3) / 2)
        assert report.best_os_sharpe == 1.3
        assert report.best_os_fold == 1

    def test_walkforward_report_repr(self):
        """Test string representation."""
        report = WalkForwardReport(
            train_window_days=90,
            test_window_days=30,
            search_method="random",
            n_samples=100,
        )

        fold = WalkForwardFoldResult(
            fold_number=0,
            train_start=datetime(2025, 1, 1),
            train_end=datetime(2025, 4, 1),
            test_start=datetime(2025, 4, 1),
            test_end=datetime(2025, 5, 1),
            is_optimal_params={},
            is_optimal_sharpe=1.5,
            is_optimal_metrics={},
            os_optimal_sharpe=1.2,
            os_optimal_metrics={},
            os_overfit_ratio=1.25,
            num_in_sample_backtests=100,
            num_out_of_sample_backtests=1,
        )

        report.add_fold(fold)
        repr_str = repr(report)
        assert "1 folds" in repr_str


class TestSensitivityResult:
    """Test SensitivityResult for 1D sensitivity analysis."""

    def test_sensitivity_result_creation(self):
        """Test creating a SensitivityResult."""
        result = SensitivityResult(
            parameter_name="lookback_period",
            optimal_value=50.0,
            parameter_values=[20.0, 30.0, 40.0, 50.0, 60.0, 70.0],
            metric_name="sharpe_ratio",
            metric_values=[1.2, 1.3, 1.45, 1.5, 1.48, 1.40],
            optimal_metric=1.5,
            sensitivity_slope=0.01,
            is_robust=False,
        )

        assert result.parameter_name == "lookback_period"
        assert result.optimal_metric == 1.5
        assert result.is_robust is False

    def test_sensitivity_result_robust(self):
        """Test SensitivityResult for robust parameter (flat curve)."""
        result = SensitivityResult(
            parameter_name="min_correlation",
            optimal_value=0.7,
            parameter_values=[0.5, 0.6, 0.7, 0.8, 0.9],
            metric_name="sharpe_ratio",
            metric_values=[1.48, 1.49, 1.5, 1.49, 1.48],
            optimal_metric=1.5,
            sensitivity_slope=0.0,
            is_robust=True,
        )

        assert result.is_robust is True


class TestInteractionResult:
    """Test InteractionResult for 2D parameter interactions."""

    def test_interaction_result_creation(self):
        """Test creating an InteractionResult."""
        heatmap = [[1.2, 1.3, 1.25], [1.35, 1.5, 1.45], [1.3, 1.4, 1.35]]
        result = InteractionResult(
            param1_name="lookback_period",
            param2_name="zscore_entry",
            param1_values=[30.0, 50.0, 70.0],
            param2_values=[1.5, 2.0, 2.5],
            metric_name="sharpe_ratio",
            heatmap=heatmap,
            peak_value=1.5,
            peak_params=(50.0, 2.0),
            correlation=0.3,
        )

        assert result.param1_name == "lookback_period"
        assert result.peak_value == 1.5
        assert result.correlation == 0.3


class TestMonteCarloResult:
    """Test MonteCarloResult for robustness analysis."""

    def test_monte_carlo_result_creation(self):
        """Test creating a MonteCarloResult."""
        sharpes = [1.4, 1.45, 1.5, 1.52, 1.48, 1.46, 1.51, 1.49, 1.47, 1.43]
        result = MonteCarloResult(
            optimal_params={
                "lookback_period": 50.0,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
            n_samples=1000,
            perturbation_std=0.1,
            perturbed_sharpes=sharpes,
            perturbed_drawdowns=[
                0.08,
                0.09,
                0.075,
                0.085,
                0.08,
                0.082,
                0.079,
                0.081,
                0.078,
                0.083,
            ],
            perturbed_returns=[
                0.25,
                0.26,
                0.24,
                0.27,
                0.25,
                0.26,
                0.24,
                0.25,
                0.26,
                0.24,
            ],
            mean_sharpe=1.48,
            std_sharpe=0.03,
            p5_sharpe=1.43,
            p25_sharpe=1.46,
            p50_sharpe=1.48,
            p75_sharpe=1.50,
            p95_sharpe=1.52,
            mean_drawdown=0.081,
            std_drawdown=0.003,
            robustness_score=50.0,
        )

        assert result.n_samples == 1000
        assert result.mean_sharpe == 1.48
        assert result.robustness_score == 50.0

    def test_monte_carlo_result_repr(self):
        """Test string representation."""
        result = MonteCarloResult(
            optimal_params={},
            n_samples=1000,
            perturbation_std=0.1,
            perturbed_sharpes=[],
            perturbed_drawdowns=[],
            perturbed_returns=[],
            mean_sharpe=1.48,
            std_sharpe=0.03,
            p5_sharpe=1.43,
            p25_sharpe=1.46,
            p50_sharpe=1.48,
            p75_sharpe=1.50,
            p95_sharpe=1.52,
            mean_drawdown=0.081,
            std_drawdown=0.003,
            robustness_score=50.0,
        )
        repr_str = repr(result)
        assert "mean_sharpe=1.48" in repr_str
        assert "robustness=50.00" in repr_str


class TestResultsIntegration:
    """Integration tests for results data structures."""

    def test_walkforward_report_multiple_folds(self):
        """Test WalkForwardReport with multiple folds."""
        report = WalkForwardReport(
            train_window_days=90,
            test_window_days=30,
            search_method="random",
            n_samples=100,
        )

        # Add 3 folds with varying performance
        sharpes_is = [1.5, 1.6, 1.4]
        sharpes_os = [1.2, 1.3, 1.1]

        for fold_idx in range(3):
            fold = WalkForwardFoldResult(
                fold_number=fold_idx,
                train_start=datetime(2025, 1, 1) + timedelta(days=30 * fold_idx),
                train_end=datetime(2025, 4, 1) + timedelta(days=30 * fold_idx),
                test_start=datetime(2025, 4, 1) + timedelta(days=30 * fold_idx),
                test_end=datetime(2025, 5, 1) + timedelta(days=30 * fold_idx),
                is_optimal_params={},
                is_optimal_sharpe=sharpes_is[fold_idx],
                is_optimal_metrics={},
                os_optimal_sharpe=sharpes_os[fold_idx],
                os_optimal_metrics={},
                os_overfit_ratio=sharpes_is[fold_idx] / sharpes_os[fold_idx],
                num_in_sample_backtests=100,
                num_out_of_sample_backtests=1,
            )
            report.add_fold(fold)

        # Check aggregates
        assert len(report.folds) == 3
        assert report.avg_is_sharpe == pytest.approx(sum(sharpes_is) / 3)
        assert report.avg_os_sharpe == pytest.approx(sum(sharpes_os) / 3)
        assert report.best_os_sharpe == max(sharpes_os)
