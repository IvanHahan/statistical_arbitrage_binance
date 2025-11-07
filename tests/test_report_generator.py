"""Unit tests for report generation.

Tests for ReportGenerator with markdown, CSV, JSON exports and visualization specs.
Target coverage: ≥80%
"""

import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from src.optimization.report_generator import ReportGenerator
from src.optimization.results import (
    InteractionResult,
    MonteCarloResult,
    OptimizationResult,
    SensitivityResult,
)


@pytest.fixture
def sample_results():
    """Generate sample OptimizationResult for testing."""
    results = []
    for i in range(5):
        result = OptimizationResult(
            parameters={
                "lookback_period": 50.0 + i * 10,
                "zscore_entry": 2.0 + i * 0.1,
                "zscore_exit": 0.5 + i * 0.05,
                "min_correlation": 0.7 + i * 0.02,
            },
            sharpe_ratio=1.5 + i * 0.2,
            max_drawdown=0.10 - i * 0.01,
            win_rate=0.55 + i * 0.02,
            profit_factor=1.8 + i * 0.1,
            total_return=0.25 + i * 0.05,
            annual_return=0.30 + i * 0.05,
            sortino_ratio=2.1 + i * 0.2,
            calmar_ratio=3.75 + i * 0.3,
            recovery_factor=2.5 + i * 0.2,
            consecutive_wins=5 + i,
            consecutive_losses=3 - i,
            num_trades=42 + i * 5,
            avg_trade_return=0.006 + i * 0.001,
            std_trade_return=0.012 + i * 0.002,
            largest_win=0.05 + i * 0.01,
            largest_loss=-0.03 - i * 0.01,
            backtest_start_date=datetime(2024, 1, 1),
            backtest_end_date=datetime(2024, 12, 31),
        )
        results.append(result)
    return results


@pytest.fixture
def sensitivity_results():
    """Generate sample SensitivityResult for testing."""
    return [
        SensitivityResult(
            parameter_name="lookback_period",
            optimal_value=50.0,
            parameter_values=[30.0, 40.0, 50.0, 60.0, 70.0],
            metric_name="sharpe_ratio",
            metric_values=[1.2, 1.4, 1.6, 1.5, 1.3],
            optimal_metric=1.6,
            sensitivity_slope=0.02,
            is_robust=False,
        ),
        SensitivityResult(
            parameter_name="zscore_entry",
            optimal_value=2.0,
            parameter_values=[1.5, 1.75, 2.0, 2.25, 2.5],
            metric_name="sharpe_ratio",
            metric_values=[1.4, 1.55, 1.6, 1.55, 1.4],
            optimal_metric=1.6,
            sensitivity_slope=0.01,
            is_robust=True,
        ),
    ]


@pytest.fixture
def interaction_results():
    """Generate sample InteractionResult for testing."""
    heatmap = [
        [1.2, 1.3, 1.4, 1.3],
        [1.3, 1.5, 1.6, 1.5],
        [1.4, 1.6, 1.7, 1.6],
        [1.3, 1.5, 1.6, 1.5],
    ]
    return [
        InteractionResult(
            param1_name="lookback_period",
            param2_name="zscore_entry",
            param1_values=[30.0, 40.0, 50.0, 60.0],
            param2_values=[1.5, 2.0, 2.5, 3.0],
            metric_name="sharpe_ratio",
            heatmap=heatmap,
            peak_value=1.7,
            peak_params=(50.0, 2.5),
            correlation=0.35,
        ),
    ]


@pytest.fixture
def monte_carlo_result():
    """Generate sample MonteCarloResult for testing."""
    return MonteCarloResult(
        optimal_params={
            "lookback_period": 50.0,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        },
        n_samples=1000,
        perturbation_std=0.1,
        perturbed_sharpes=[1.4, 1.5, 1.6, 1.5, 1.4] * 200,
        perturbed_drawdowns=[0.09, 0.10, 0.11, 0.10, 0.09] * 200,
        perturbed_returns=[0.20, 0.25, 0.30, 0.25, 0.20] * 200,
        mean_sharpe=1.5,
        std_sharpe=0.1,
        p5_sharpe=1.35,
        p25_sharpe=1.45,
        p50_sharpe=1.5,
        p75_sharpe=1.55,
        p95_sharpe=1.65,
        mean_drawdown=0.10,
        std_drawdown=0.01,
        robustness_score=7.5,
    )


class TestReportGeneratorInit:
    """Test ReportGenerator initialization."""

    def test_init_with_default_output_dir(self):
        """Test initialization with default output directory."""
        with TemporaryDirectory() as tmpdir:
            # Change to temp directory
            original_cwd = Path.cwd()
            try:
                import os

                os.chdir(tmpdir)
                gen = ReportGenerator()
                assert gen.output_dir.name == "optimization_reports"
            finally:
                os.chdir(original_cwd)

    def test_init_with_custom_output_dir(self):
        """Test initialization with custom output directory."""
        with TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir) / "custom_reports"
            gen = ReportGenerator(output_dir)
            assert gen.output_dir == output_dir
            assert gen.output_dir.exists()

    def test_init_creates_output_directory(self):
        """Test that output directory is created if it doesn't exist."""
        with TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir) / "nested" / "reports"
            gen = ReportGenerator(output_dir)
            assert output_dir.exists()


class TestMarkdownGeneration:
    """Test markdown report generation."""

    def test_generate_findings_markdown_basic(self, sample_results):
        """Test basic markdown generation."""
        gen = ReportGenerator()
        markdown = gen.generate_findings_markdown(results=sample_results)

        assert isinstance(markdown, str)
        assert len(markdown) > 0
        assert "# Strategy Parameter Optimization Report" in markdown
        assert "## Executive Summary" in markdown

    def test_markdown_includes_best_results(self, sample_results):
        """Test markdown includes best result metrics."""
        gen = ReportGenerator()
        markdown = gen.generate_findings_markdown(results=sample_results)

        # Should reference best result
        best_result = max(sample_results, key=lambda r: r.sharpe_ratio)
        assert f"{best_result.sharpe_ratio:.2f}" in markdown
        assert f"{best_result.total_return:.2%}" in markdown

    def test_markdown_with_sensitivity(self, sample_results, sensitivity_results):
        """Test markdown generation with sensitivity results."""
        gen = ReportGenerator()
        markdown = gen.generate_findings_markdown(
            results=sample_results,
            sensitivity_results=sensitivity_results,
        )

        assert "## Parameter Sensitivity Analysis" in markdown
        for sr in sensitivity_results:
            assert sr.parameter_name in markdown

    def test_markdown_with_interactions(self, sample_results, interaction_results):
        """Test markdown generation with interaction results."""
        gen = ReportGenerator()
        markdown = gen.generate_findings_markdown(
            results=sample_results,
            interaction_results=interaction_results,
        )

        assert "## Parameter Interaction Analysis" in markdown

    def test_markdown_with_monte_carlo(self, sample_results, monte_carlo_result):
        """Test markdown generation with Monte Carlo result."""
        gen = ReportGenerator()
        markdown = gen.generate_findings_markdown(
            results=sample_results,
            monte_carlo_result=monte_carlo_result,
        )

        assert "## Monte Carlo Robustness Analysis" in markdown
        assert f"{monte_carlo_result.mean_sharpe:.2f}" in markdown

    def test_markdown_with_recommendations(self, sample_results):
        """Test markdown includes recommendations section."""
        gen = ReportGenerator()
        markdown = gen.generate_findings_markdown(results=sample_results)

        assert "## Parameter Recommendations" in markdown


class TestCSVExport:
    """Test CSV export functionality."""

    def test_export_results_csv(self, sample_results):
        """Test CSV export creation."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            csv_path = gen.export_results_csv(sample_results)

            assert csv_path.exists()
            assert csv_path.suffix == ".csv"

    def test_csv_file_content(self, sample_results):
        """Test CSV file has correct content."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            csv_path = gen.export_results_csv(sample_results)

            with open(csv_path, "r") as f:
                lines = f.readlines()

            # Should have header + results
            assert len(lines) == len(sample_results) + 1

            # Check header contains expected columns
            header = lines[0]
            assert "lookback_period" in header
            assert "zscore_entry" in header
            assert "sharpe_ratio" in header
            assert "max_drawdown" in header

    def test_csv_sorted_by_sharpe(self, sample_results):
        """Test CSV results are sorted by Sharpe ratio."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            csv_path = gen.export_results_csv(sample_results)

            import csv

            with open(csv_path, "r") as f:
                reader = csv.DictReader(f)
                rows = list(reader)

            # Check sharpe values are descending
            sharpes = [float(row["sharpe_ratio"]) for row in rows]
            assert sharpes == sorted(sharpes, reverse=True)

    def test_export_csv_with_invalid_results(self):
        """Test CSV export handles invalid results."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))

            # Mix of valid and invalid results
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

            csv_path = gen.export_results_csv([invalid_result])
            assert csv_path.exists()


class TestJSONExport:
    """Test JSON export functionality."""

    def test_export_results_json(self, sample_results):
        """Test JSON export creation."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            json_path = gen.export_results_json(sample_results)

            assert json_path.exists()
            assert json_path.suffix == ".json"

    def test_json_file_content(self, sample_results):
        """Test JSON file has correct structure."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            json_path = gen.export_results_json(sample_results)

            with open(json_path, "r") as f:
                data = json.load(f)

            assert "metadata" in data
            assert "results" in data
            assert len(data["results"]) == len(sample_results)

    def test_json_includes_all_metrics(self, sample_results):
        """Test JSON includes all optimization metrics."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            json_path = gen.export_results_json(sample_results)

            with open(json_path, "r") as f:
                data = json.load(f)

            first_result = data["results"][0]
            assert "parameters" in first_result
            assert "sharpe_ratio" in first_result
            assert "max_drawdown" in first_result
            assert "num_trades" in first_result

    def test_json_with_sensitivity(self, sample_results, sensitivity_results):
        """Test JSON export with sensitivity results."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            json_path = gen.export_results_json(
                results=sample_results,
                sensitivity_results=sensitivity_results,
            )

            with open(json_path, "r") as f:
                data = json.load(f)

            assert "sensitivity" in data
            assert len(data["sensitivity"]) == len(sensitivity_results)

    def test_json_with_interactions(self, sample_results, interaction_results):
        """Test JSON export with interaction results."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            json_path = gen.export_results_json(
                results=sample_results,
                interaction_results=interaction_results,
            )

            with open(json_path, "r") as f:
                data = json.load(f)

            assert "interactions" in data

    def test_json_with_monte_carlo(self, sample_results, monte_carlo_result):
        """Test JSON export with Monte Carlo result."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            json_path = gen.export_results_json(
                results=sample_results,
                monte_carlo_result=monte_carlo_result,
            )

            with open(json_path, "r") as f:
                data = json.load(f)

            assert "monte_carlo" in data
            mc_data = data["monte_carlo"]
            assert "mean_sharpe" in mc_data
            assert "robustness_score" in mc_data


class TestVisualizationSpecs:
    """Test visualization specification generation."""

    def test_generate_visualization_specs(
        self, sensitivity_results, interaction_results
    ):
        """Test visualization spec generation."""
        gen = ReportGenerator()
        specs = gen.generate_visualization_specs(
            sensitivity_results=sensitivity_results,
            interaction_results=interaction_results,
        )

        assert isinstance(specs, dict)
        assert len(specs) > 0

    def test_visualization_specs_include_1d(self, sensitivity_results):
        """Test specs include 1D sensitivity plots."""
        gen = ReportGenerator()
        specs = gen.generate_visualization_specs(
            sensitivity_results=sensitivity_results,
            interaction_results=[],
        )

        # Should have one entry per sensitivity result
        assert len(specs) == len(sensitivity_results)

        for spec in specs.values():
            assert spec["type"] == "line"
            assert "x_label" in spec
            assert "y_label" in spec
            assert "x_data" in spec
            assert "y_data" in spec

    def test_visualization_specs_include_2d(self, interaction_results):
        """Test specs include 2D interaction plots."""
        gen = ReportGenerator()
        specs = gen.generate_visualization_specs(
            sensitivity_results=[],
            interaction_results=interaction_results,
        )

        # Should have one entry per interaction result
        assert len(specs) == len(interaction_results)

        for spec in specs.values():
            assert spec["type"] == "heatmap"
            assert "heatmap" in spec
            assert "peak_value" in spec


class TestReportGeneratorEdgeCases:
    """Test edge cases and error handling."""

    def test_export_empty_results_csv(self):
        """Test CSV export with empty results."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            csv_path = gen.export_results_csv([])
            assert csv_path.exists()

    def test_export_empty_results_json(self):
        """Test JSON export with empty results."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            json_path = gen.export_results_json([])
            assert json_path.exists()

    def test_markdown_with_empty_results(self):
        """Test markdown generation with empty results."""
        gen = ReportGenerator()
        markdown = gen.generate_findings_markdown(results=[])

        assert "# Strategy Parameter Optimization Report" in markdown
        # Should still contain main sections
        assert "## Executive Summary" in markdown

    def test_export_with_custom_filenames(self, sample_results):
        """Test export with custom filenames."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))
            csv_path = gen.export_results_csv(
                sample_results, filename="custom_results.csv"
            )
            assert csv_path.name == "custom_results.csv"

            json_path = gen.export_results_json(
                sample_results, filename="custom_results.json"
            )
            assert json_path.name == "custom_results.json"


class TestIntegration:
    """Integration tests for report generation."""

    def test_full_report_generation_workflow(
        self,
        sample_results,
        sensitivity_results,
        interaction_results,
        monte_carlo_result,
    ):
        """Test complete report generation workflow."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))

            # Generate all reports
            markdown = gen.generate_findings_markdown(
                results=sample_results,
                sensitivity_results=sensitivity_results,
                interaction_results=interaction_results,
                monte_carlo_result=monte_carlo_result,
            )

            csv_path = gen.export_results_csv(sample_results)
            json_path = gen.export_results_json(
                results=sample_results,
                sensitivity_results=sensitivity_results,
                interaction_results=interaction_results,
                monte_carlo_result=monte_carlo_result,
            )

            specs = gen.generate_visualization_specs(
                sensitivity_results=sensitivity_results,
                interaction_results=interaction_results,
            )

            # Verify all artifacts are created
            assert markdown and len(markdown) > 0
            assert csv_path.exists()
            assert json_path.exists()
            assert len(specs) > 0

    def test_report_generation_consistency(self, sample_results):
        """Test that reports are consistent across formats."""
        with TemporaryDirectory() as tmpdir:
            gen = ReportGenerator(Path(tmpdir))

            # Generate reports
            markdown = gen.generate_findings_markdown(results=sample_results)
            json_path = gen.export_results_json(results=sample_results)

            # Extract key info from JSON
            with open(json_path, "r") as f:
                data = json.load(f)

            best_result = max(sample_results, key=lambda r: r.sharpe_ratio)

            # Best result should be consistent
            assert f"{best_result.sharpe_ratio:.2f}" in markdown
            assert data["results"][0]["sharpe_ratio"] == best_result.sharpe_ratio
