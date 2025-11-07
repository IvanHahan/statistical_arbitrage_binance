"""End-to-end integration tests for strategy parameter optimization.

Tests complete optimization workflow:
1. Parameter search (grid/random)
2. Sensitivity analysis
3. Monte Carlo robustness
4. Report generation

Target coverage: ≥80%
"""

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from src.optimization.parameter_space import ParameterSpace
from src.optimization.report_generator import ReportGenerator
from src.optimization.results import OptimizationResult
from src.optimization.sensitivity_analyzer import SensitivityAnalyzer


@pytest.fixture
def sample_optimization_results():
    """Generate comprehensive sample results for E2E testing."""
    results = []

    # Create a more realistic parameter grid
    lookback_values = [20.0, 35.0, 50.0, 65.0, 80.0]
    zscore_entry_values = [1.5, 2.0, 2.5]
    zscore_exit_values = [0.3, 0.5, 0.7]
    min_correlation_values = [0.5, 0.7]

    for lb in lookback_values:
        for ze in zscore_entry_values:
            for zx in zscore_exit_values:
                for mc in min_correlation_values:
                    # Simulate realistic performance variation
                    sharpe_base = 1.2
                    sharpe_base += 0.15 * (1 - abs(lb - 50.0) / 50.0)
                    sharpe_base += 0.1 * (1 - abs(ze - 2.0) / 1.0)
                    sharpe_base += 0.05 * (0.5 - abs(zx - 0.5)) / 0.4
                    sharpe_base += 0.05 * (1 - abs(mc - 0.6) / 0.2)

                    result = OptimizationResult(
                        parameters={
                            "lookback_period": lb,
                            "zscore_entry": ze,
                            "zscore_exit": zx,
                            "min_correlation": mc,
                        },
                        sharpe_ratio=max(0.5, sharpe_base),
                        max_drawdown=0.12 - 0.02 * (sharpe_base / 1.5),
                        win_rate=0.50 + 0.05 * (sharpe_base / 1.5),
                        profit_factor=1.5 + 0.3 * (sharpe_base / 1.5),
                        total_return=0.20 + 0.10 * (sharpe_base / 1.5),
                        annual_return=0.25 + 0.10 * (sharpe_base / 1.5),
                        sortino_ratio=sharpe_base * 1.3,
                        calmar_ratio=sharpe_base * 2.0,
                        recovery_factor=2.0 + 0.5 * (sharpe_base / 1.5),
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


class TestOptimizationWorkflow:
    """Test complete optimization workflow."""

    def test_parameter_space_generation(self):
        """Test parameter space generation."""
        param_space = ParameterSpace()

        # Verify default ranges
        assert "lookback_period" in param_space.ranges
        assert "zscore_entry" in param_space.ranges
        assert "zscore_exit" in param_space.ranges
        assert "min_correlation" in param_space.ranges

        # Generate grid
        grid = param_space.generate_grid()
        assert len(grid) > 0
        assert all(isinstance(p, dict) for p in grid)

    def test_grid_search_generation(self):
        """Test grid search parameter generation."""
        param_space = ParameterSpace()
        grid_params = param_space.generate_grid()

        # Each param set should have all required parameters
        for params in grid_params:
            assert "lookback_period" in params
            assert "zscore_entry" in params
            assert "zscore_exit" in params
            assert "min_correlation" in params

    def test_random_search_generation(self):
        """Test random search parameter generation."""
        param_space = ParameterSpace()
        random_params = param_space.generate_random(n_samples=50)

        assert len(random_params) == 50
        assert all(isinstance(p, dict) for p in random_params)

        # Each param set should have all required parameters
        for params in random_params:
            assert "lookback_period" in params
            assert "zscore_entry" in params
            assert "zscore_exit" in params
            assert "min_correlation" in params

    def test_sensitivity_analysis_workflow(self, sample_optimization_results):
        """Test complete sensitivity analysis workflow."""
        analyzer = SensitivityAnalyzer(sample_optimization_results)

        # 1D sensitivity for all parameters
        sensitivity_results = []
        for param_name in [
            "lookback_period",
            "zscore_entry",
            "zscore_exit",
            "min_correlation",
        ]:
            sr = analyzer.analyze_1d_sensitivity(
                parameter_name=param_name,
                metric_name="sharpe_ratio",
            )
            sensitivity_results.append(sr)

        assert len(sensitivity_results) == 4
        assert all(
            sr.parameter_name
            in [
                "lookback_period",
                "zscore_entry",
                "zscore_exit",
                "min_correlation",
            ]
            for sr in sensitivity_results
        )

    def test_interaction_analysis_workflow(self, sample_optimization_results):
        """Test complete interaction analysis workflow."""
        analyzer = SensitivityAnalyzer(sample_optimization_results)

        # 2D interactions
        interaction_results = []
        param_pairs = [
            ("lookback_period", "zscore_entry"),
            ("zscore_entry", "zscore_exit"),
            ("lookback_period", "min_correlation"),
        ]

        for param1, param2 in param_pairs:
            ir = analyzer.analyze_2d_interaction(
                param1_name=param1,
                param2_name=param2,
                metric_name="sharpe_ratio",
            )
            interaction_results.append(ir)

        assert len(interaction_results) == 3
        assert all(
            (ir.param1_name, ir.param2_name) in param_pairs
            for ir in interaction_results
        )

    def test_monte_carlo_analysis_workflow(self, sample_optimization_results):
        """Test Monte Carlo robustness analysis workflow."""
        analyzer = SensitivityAnalyzer(sample_optimization_results)
        best_result = max(
            sample_optimization_results,
            key=lambda r: r.sharpe_ratio,
        )

        mc_result = analyzer.monte_carlo_robustness(
            optimal_params=best_result.parameters,
            n_samples=500,
            perturbation_std=0.1,
        )

        assert mc_result.n_samples == 500
        assert mc_result.mean_sharpe > 0
        assert mc_result.robustness_score > 0

    def test_report_generation_workflow(self, sample_optimization_results):
        """Test complete report generation workflow."""
        with TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir)
            gen = ReportGenerator(output_dir)

            # Generate all report types
            markdown = gen.generate_findings_markdown(
                results=sample_optimization_results
            )
            csv_path = gen.export_results_csv(sample_optimization_results)
            json_path = gen.export_results_json(sample_optimization_results)

            # Verify all reports created
            assert markdown and len(markdown) > 0
            assert csv_path.exists()
            assert json_path.exists()

    def test_full_optimization_workflow(self, sample_optimization_results):
        """Test complete end-to-end optimization workflow."""
        with TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir)

            # Step 1: Analyze parameters
            analyzer = SensitivityAnalyzer(sample_optimization_results)

            # 1D sensitivity
            sensitivity_results = []
            for param in [
                "lookback_period",
                "zscore_entry",
                "zscore_exit",
            ]:
                sr = analyzer.analyze_1d_sensitivity(
                    parameter_name=param,
                    metric_name="sharpe_ratio",
                )
                sensitivity_results.append(sr)

            # 2D interactions
            interaction_results = []
            ir = analyzer.analyze_2d_interaction(
                param1_name="lookback_period",
                param2_name="zscore_entry",
            )
            interaction_results.append(ir)

            # Monte Carlo
            best_result = max(
                sample_optimization_results,
                key=lambda r: r.sharpe_ratio,
            )
            mc_result = analyzer.monte_carlo_robustness(
                optimal_params=best_result.parameters,
                n_samples=100,
            )

            # Step 2: Generate reports
            gen = ReportGenerator(output_dir)

            markdown = gen.generate_findings_markdown(
                results=sample_optimization_results,
                sensitivity_results=sensitivity_results,
                interaction_results=interaction_results,
                monte_carlo_result=mc_result,
            )

            csv_path = gen.export_results_csv(sample_optimization_results)

            json_path = gen.export_results_json(
                results=sample_optimization_results,
                sensitivity_results=sensitivity_results,
                interaction_results=interaction_results,
                monte_carlo_result=mc_result,
            )

            specs = gen.generate_visualization_specs(
                sensitivity_results=sensitivity_results,
                interaction_results=interaction_results,
            )

            # Verify complete workflow
            assert markdown and len(markdown) > 1000
            assert csv_path.exists()
            assert json_path.exists()
            assert len(specs) > 0
            assert "Best from Backtest Analysis" in markdown
            assert "Monte Carlo Robustness Analysis" in markdown


class TestAnalysisConsistency:
    """Test consistency across analysis components."""

    def test_sensitivity_metrics_consistency(self, sample_optimization_results):
        """Test sensitivity analysis is consistent across runs."""
        analyzer = SensitivityAnalyzer(sample_optimization_results)

        result1 = analyzer.analyze_1d_sensitivity(
            parameter_name="lookback_period",
            metric_name="sharpe_ratio",
        )

        result2 = analyzer.analyze_1d_sensitivity(
            parameter_name="lookback_period",
            metric_name="sharpe_ratio",
        )

        # Results should be identical
        assert result1.optimal_value == result2.optimal_value
        assert result1.optimal_metric == result2.optimal_metric

    def test_interaction_metrics_consistency(self, sample_optimization_results):
        """Test interaction analysis is consistent across runs."""
        analyzer = SensitivityAnalyzer(sample_optimization_results)

        result1 = analyzer.analyze_2d_interaction(
            param1_name="lookback_period",
            param2_name="zscore_entry",
        )

        result2 = analyzer.analyze_2d_interaction(
            param1_name="lookback_period",
            param2_name="zscore_entry",
        )

        # Peak values should be identical
        assert result1.peak_value == result2.peak_value
        assert result1.peak_params == result2.peak_params

    def test_report_content_consistency(self, sample_optimization_results):
        """Test report content is consistent (excluding timestamps)."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))

            markdown1 = gen.generate_findings_markdown(
                results=sample_optimization_results
            )
            markdown2 = gen.generate_findings_markdown(
                results=sample_optimization_results
            )

            # Report content should be identical except for timestamp
            # Remove timestamp lines for comparison
            def remove_timestamp(md):
                lines = md.split("\n")
                return "\n".join(
                    [line for line in lines if not line.startswith("**Generated:**")]
                )

            assert remove_timestamp(markdown1) == remove_timestamp(markdown2)


class TestDataQuality:
    """Test data quality checks in optimization workflow."""

    def test_sensitivity_with_high_quality_results(self):
        """Test sensitivity analysis with clean results."""
        # Create perfectly valid results
        results = []
        for i in range(10):
            result = OptimizationResult(
                parameters={
                    "lookback_period": 20.0 + i * 5,
                    "zscore_entry": 1.5 + i * 0.1,
                    "zscore_exit": 0.3 + i * 0.05,
                    "min_correlation": 0.7,
                },
                sharpe_ratio=1.0 + i * 0.1,
                max_drawdown=0.10 - i * 0.005,
                win_rate=0.50 + i * 0.02,
                profit_factor=1.5 + i * 0.05,
                total_return=0.20 + i * 0.02,
                annual_return=0.25 + i * 0.02,
                sortino_ratio=1.3 + i * 0.1,
                calmar_ratio=2.0 + i * 0.1,
                recovery_factor=2.0 + i * 0.1,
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

        analyzer = SensitivityAnalyzer(results)
        sr = analyzer.analyze_1d_sensitivity(
            parameter_name="lookback_period",
            metric_name="sharpe_ratio",
        )

        assert sr is not None
        assert sr.optimal_value is not None

    def test_results_filtering(self):
        """Test that invalid results are filtered correctly."""
        # Mix valid and invalid results
        valid_results = []
        invalid_results = []

        for i in range(3):
            valid = OptimizationResult(
                parameters={
                    "lookback_period": 50.0,
                    "zscore_entry": 2.0,
                    "zscore_exit": 0.5,
                    "min_correlation": 0.7,
                },
                sharpe_ratio=1.5 + i * 0.1,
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
            valid_results.append(valid)

            invalid = OptimizationResult(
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
            invalid_results.append(invalid)

        analyzer = SensitivityAnalyzer(valid_results + invalid_results)

        # Should filter to only valid results
        assert len(analyzer.results) == len(valid_results)


class TestOptimizationPhases:
    """Test individual optimization phases."""

    def test_phase_1_parameter_space(self):
        """Test Phase 1: Parameter space definition."""
        ps = ParameterSpace()

        # Verify ranges
        assert ps.ranges["lookback_period"].min_value >= 10
        assert ps.ranges["zscore_entry"].min_value > 0
        assert ps.ranges["zscore_exit"].min_value < ps.ranges["zscore_entry"].min_value

    def test_phase_2_search_methods(self):
        """Test Phase 2: Search method implementations."""
        ps = ParameterSpace()

        grid = ps.generate_grid()
        random = ps.generate_random(n_samples=100)

        assert len(grid) > 0
        assert len(random) == 100

    def test_phase_3_sensitivity(self, sample_optimization_results):
        """Test Phase 3: Sensitivity analysis implementation."""
        analyzer = SensitivityAnalyzer(sample_optimization_results)

        sensitivity_results = []
        for param in [
            "lookback_period",
            "zscore_entry",
            "zscore_exit",
            "min_correlation",
        ]:
            sr = analyzer.analyze_1d_sensitivity(
                parameter_name=param,
                metric_name="sharpe_ratio",
            )
            sensitivity_results.append(sr)

        assert len(sensitivity_results) == 4

    def test_phase_4_reporting(self, sample_optimization_results):
        """Test Phase 4: Report generation implementation."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))

            markdown = gen.generate_findings_markdown(sample_optimization_results)
            csv_path = gen.export_results_csv(sample_optimization_results)
            json_path = gen.export_results_json(sample_optimization_results)

            assert markdown
            assert csv_path.exists()
            assert json_path.exists()
