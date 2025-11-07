"""Report generation for optimization analysis.

Responsibilities:
- Generate markdown findings report with key insights
- Export optimization results to CSV
- Export detailed results to JSON
- Create visualization specifications for plotting
- Generate parameter recommendations

Per docs/design_t011_parameter_optimization.md §4.4
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from src.optimization.results import (
    InteractionResult,
    MonteCarloResult,
    OptimizationResult,
    SensitivityResult,
    WalkForwardReport,
)
from src.utils.logging import logger


class ReportGenerator:
    """Generates reports and exports for optimization analysis."""

    def __init__(self, output_dir: Optional[Path] = None):
        """Initialize report generator.

        Args:
            output_dir: Directory to save reports (created if doesn't exist)
        """
        self.output_dir = output_dir or Path("optimization_reports")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"ReportGenerator initialized with output_dir={self.output_dir}")

    def generate_findings_markdown(
        self,
        results: List[OptimizationResult],
        sensitivity_results: Optional[List[SensitivityResult]] = None,
        interaction_results: Optional[List[InteractionResult]] = None,
        monte_carlo_result: Optional[MonteCarloResult] = None,
        walkforward_report: Optional[WalkForwardReport] = None,
    ) -> str:
        """Generate comprehensive markdown findings report.

        Args:
            results: List of optimization results
            sensitivity_results: Optional 1D sensitivity analysis results
            interaction_results: Optional 2D interaction analysis results
            monte_carlo_result: Optional Monte Carlo robustness result
            walkforward_report: Optional walk-forward validation report

        Returns:
            Markdown string with findings
        """
        lines = []

        # Header
        lines.append("# Strategy Parameter Optimization Report")
        lines.append("")
        lines.append(f"**Generated:** {datetime.utcnow().isoformat()}")
        lines.append("")

        # Executive Summary
        lines.append("## Executive Summary")
        lines.append("")

        valid_results = [r for r in results if r.is_valid()]
        if valid_results:
            best_result = max(valid_results, key=lambda r: r.sharpe_ratio)
            lines.append(f"- **Backtests Analyzed:** {len(valid_results)}")
            lines.append(f"- **Best Sharpe Ratio:** {best_result.sharpe_ratio:.2f}")
            lines.append(f"- **Best Total Return:** {best_result.total_return:.2%}")
            lines.append(f"- **Best Max Drawdown:** {best_result.max_drawdown:.2%}")
            lines.append("")

        # Walk-Forward Results
        if walkforward_report:
            lines.extend(self._format_walkforward_section(walkforward_report))

        # 1D Sensitivity Analysis
        if sensitivity_results:
            lines.extend(self._format_sensitivity_section(sensitivity_results))

        # 2D Interaction Analysis
        if interaction_results:
            lines.extend(self._format_interaction_section(interaction_results))

        # Monte Carlo Robustness
        if monte_carlo_result:
            lines.extend(self._format_monte_carlo_section(monte_carlo_result))

        # Parameter Recommendations
        lines.extend(
            self._format_recommendations(
                results,
                sensitivity_results,
                walkforward_report,
                monte_carlo_result,
            )
        )

        # Detailed Results
        lines.append("## Top 10 Parameter Sets")
        lines.append("")
        lines.extend(self._format_results_table(results, max_rows=10))
        lines.append("")

        report = "\n".join(lines)
        logger.info(f"Generated findings markdown report ({len(report)} chars)")
        return report

    def export_results_csv(
        self,
        results: List[OptimizationResult],
        filename: str = "optimization_results.csv",
    ) -> Path:
        """Export optimization results to CSV.

        Args:
            results: List of OptimizationResult
            filename: CSV filename

        Returns:
            Path to created CSV file
        """
        try:
            import csv
        except ImportError:
            logger.error("csv module not available")
            raise

        filepath = self.output_dir / filename

        # Get all metric names from first result, or use defaults for empty results
        if not results:
            fieldnames = [
                "sharpe_ratio",
                "max_drawdown",
                "win_rate",
                "profit_factor",
                "total_return",
                "annual_return",
                "sortino_ratio",
                "calmar_ratio",
                "recovery_factor",
                "num_trades",
                "consecutive_wins",
                "consecutive_losses",
                "avg_trade_return",
                "std_trade_return",
                "largest_win",
                "largest_loss",
                "error_message",
            ]
        else:
            sample_result = results[0]
            fieldnames = list(sample_result.parameters.keys()) + [
                "sharpe_ratio",
                "max_drawdown",
                "win_rate",
                "profit_factor",
                "total_return",
                "annual_return",
                "sortino_ratio",
                "calmar_ratio",
                "recovery_factor",
                "num_trades",
                "consecutive_wins",
                "consecutive_losses",
                "avg_trade_return",
                "std_trade_return",
                "largest_win",
                "largest_loss",
                "error_message",
            ]

        with open(filepath, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()

            for result in sorted(results, key=lambda r: r.sharpe_ratio, reverse=True):
                row = {
                    **result.parameters,
                    "sharpe_ratio": result.sharpe_ratio,
                    "max_drawdown": result.max_drawdown,
                    "win_rate": result.win_rate,
                    "profit_factor": result.profit_factor,
                    "total_return": result.total_return,
                    "annual_return": result.annual_return,
                    "sortino_ratio": result.sortino_ratio,
                    "calmar_ratio": result.calmar_ratio,
                    "recovery_factor": result.recovery_factor,
                    "num_trades": result.num_trades,
                    "consecutive_wins": result.consecutive_wins,
                    "consecutive_losses": result.consecutive_losses,
                    "avg_trade_return": result.avg_trade_return,
                    "std_trade_return": result.std_trade_return,
                    "largest_win": result.largest_win,
                    "largest_loss": result.largest_loss,
                    "error_message": result.error_message or "",
                }
                writer.writerow(row)

        logger.info(f"Exported {len(results)} results to {filepath}")
        return filepath

    def export_results_json(
        self,
        results: List[OptimizationResult],
        sensitivity_results: Optional[List[SensitivityResult]] = None,
        interaction_results: Optional[List[InteractionResult]] = None,
        monte_carlo_result: Optional[MonteCarloResult] = None,
        walkforward_report: Optional[WalkForwardReport] = None,
        filename: str = "optimization_results.json",
    ) -> Path:
        """Export detailed results to JSON.

        Args:
            results: List of OptimizationResult
            sensitivity_results: Optional sensitivity results
            interaction_results: Optional interaction results
            monte_carlo_result: Optional Monte Carlo result
            walkforward_report: Optional walk-forward report
            filename: JSON filename

        Returns:
            Path to created JSON file
        """
        filepath = self.output_dir / filename

        export_data = {
            "metadata": {
                "generated_at": datetime.utcnow().isoformat(),
                "num_results": len(results),
            },
            "results": [
                {
                    "parameters": result.parameters,
                    "sharpe_ratio": result.sharpe_ratio,
                    "max_drawdown": result.max_drawdown,
                    "win_rate": result.win_rate,
                    "profit_factor": result.profit_factor,
                    "total_return": result.total_return,
                    "annual_return": result.annual_return,
                    "sortino_ratio": result.sortino_ratio,
                    "calmar_ratio": result.calmar_ratio,
                    "recovery_factor": result.recovery_factor,
                    "num_trades": result.num_trades,
                    "consecutive_wins": result.consecutive_wins,
                    "consecutive_losses": result.consecutive_losses,
                    "avg_trade_return": result.avg_trade_return,
                    "std_trade_return": result.std_trade_return,
                    "largest_win": result.largest_win,
                    "largest_loss": result.largest_loss,
                    "error_message": result.error_message,
                }
                for result in sorted(
                    results, key=lambda r: r.sharpe_ratio, reverse=True
                )
            ],
        }

        # Add sensitivity results if provided
        if sensitivity_results:
            export_data["sensitivity"] = [
                {
                    "parameter_name": sr.parameter_name,
                    "optimal_value": sr.optimal_value,
                    "metric_name": sr.metric_name,
                    "optimal_metric": sr.optimal_metric,
                    "sensitivity_slope": sr.sensitivity_slope,
                    "is_robust": sr.is_robust,
                    "parameter_values": sr.parameter_values,
                    "metric_values": sr.metric_values,
                }
                for sr in sensitivity_results
            ]

        # Add interaction results if provided
        if interaction_results:
            export_data["interactions"] = [
                {
                    "param1_name": ir.param1_name,
                    "param2_name": ir.param2_name,
                    "metric_name": ir.metric_name,
                    "peak_value": ir.peak_value,
                    "peak_params": ir.peak_params,
                    "correlation": ir.correlation,
                    "param1_values": ir.param1_values,
                    "param2_values": ir.param2_values,
                    "heatmap": ir.heatmap,
                }
                for ir in interaction_results
            ]

        # Add Monte Carlo result if provided
        if monte_carlo_result:
            export_data["monte_carlo"] = {
                "optimal_params": monte_carlo_result.optimal_params,
                "n_samples": monte_carlo_result.n_samples,
                "perturbation_std": monte_carlo_result.perturbation_std,
                "mean_sharpe": monte_carlo_result.mean_sharpe,
                "std_sharpe": monte_carlo_result.std_sharpe,
                "p5_sharpe": monte_carlo_result.p5_sharpe,
                "p25_sharpe": monte_carlo_result.p25_sharpe,
                "p50_sharpe": monte_carlo_result.p50_sharpe,
                "p75_sharpe": monte_carlo_result.p75_sharpe,
                "p95_sharpe": monte_carlo_result.p95_sharpe,
                "mean_drawdown": monte_carlo_result.mean_drawdown,
                "std_drawdown": monte_carlo_result.std_drawdown,
                "robustness_score": monte_carlo_result.robustness_score,
            }

        # Add walk-forward results if provided
        if walkforward_report:
            export_data["walkforward"] = {
                "train_window_days": walkforward_report.train_window_days,
                "test_window_days": walkforward_report.test_window_days,
                "search_method": walkforward_report.search_method,
                "n_samples": walkforward_report.n_samples,
                "avg_is_sharpe": walkforward_report.avg_is_sharpe,
                "avg_os_sharpe": walkforward_report.avg_os_sharpe,
                "avg_overfit_ratio": walkforward_report.avg_overfit_ratio,
                "best_os_sharpe": walkforward_report.best_os_sharpe,
                "best_os_params": walkforward_report.best_os_params,
                "best_os_fold": walkforward_report.best_os_fold,
                "total_backtests": walkforward_report.total_backtests,
                "total_runtime_seconds": walkforward_report.total_runtime_seconds,
            }

        with open(filepath, "w") as f:
            json.dump(export_data, f, indent=2, default=str)

        logger.info(f"Exported detailed results to {filepath}")
        return filepath

    def generate_visualization_specs(
        self,
        sensitivity_results: List[SensitivityResult],
        interaction_results: List[InteractionResult],
    ) -> Dict[str, Dict]:
        """Generate specifications for creating plots (matplotlib/plotly).

        Args:
            sensitivity_results: List of 1D sensitivity results
            interaction_results: List of 2D interaction results

        Returns:
            Dict mapping plot names to plot specifications
        """
        specs = {}

        # 1D Sensitivity plots
        for sr in sensitivity_results:
            plot_name = f"sensitivity_{sr.parameter_name}_{sr.metric_name}"
            specs[plot_name] = {
                "type": "line",
                "title": f"Sensitivity: {sr.parameter_name} → {sr.metric_name}",
                "x_label": sr.parameter_name,
                "y_label": sr.metric_name,
                "x_data": sr.parameter_values,
                "y_data": sr.metric_values,
                "optimal_x": sr.optimal_value,
                "optimal_y": sr.optimal_metric,
                "is_robust": sr.is_robust,
            }

        # 2D Interaction plots (heatmap)
        for ir in interaction_results:
            plot_name = (
                f"interaction_{ir.param1_name}_{ir.param2_name}_{ir.metric_name}"
            )
            specs[plot_name] = {
                "type": "heatmap",
                "title": f"Interaction: {ir.param1_name} × {ir.param2_name} → {ir.metric_name}",
                "x_label": ir.param2_name,
                "y_label": ir.param1_name,
                "x_data": ir.param2_values,
                "y_data": ir.param1_values,
                "heatmap": ir.heatmap,
                "peak_value": ir.peak_value,
                "peak_params": ir.peak_params,
                "correlation": ir.correlation,
            }

        logger.info(f"Generated {len(specs)} visualization specifications")
        return specs

    @staticmethod
    def _format_walkforward_section(report: WalkForwardReport) -> List[str]:
        """Format walk-forward validation section."""
        lines = []
        lines.append("## Walk-Forward Validation")
        lines.append("")
        lines.append(
            f"- **Folds:** {len(report.folds)} "
            f"(train: {report.train_window_days}d, test: {report.test_window_days}d)"
        )
        lines.append(f"- **Average In-Sample Sharpe:** {report.avg_is_sharpe:.2f}")
        lines.append(f"- **Average Out-of-Sample Sharpe:** {report.avg_os_sharpe:.2f}")
        lines.append(
            f"- **Average Overfitting Ratio:** {report.avg_overfit_ratio:.2f}x"
        )
        lines.append(
            f"- **Best Out-of-Sample Sharpe:** {report.best_os_sharpe:.2f} "
            f"(Fold {report.best_os_fold})"
        )
        lines.append("")
        return lines

    @staticmethod
    def _format_sensitivity_section(
        sensitivity_results: List[SensitivityResult],
    ) -> List[str]:
        """Format 1D sensitivity analysis section."""
        lines = []
        lines.append("## Parameter Sensitivity Analysis")
        lines.append("")

        for sr in sensitivity_results:
            robustness_str = "Robust (insensitive)" if sr.is_robust else "Sensitive"
            lines.append(f"### {sr.parameter_name} → {sr.metric_name}")
            lines.append("")
            lines.append(f"- **Optimal Value:** {sr.optimal_value:.3f}")
            lines.append(f"- **Optimal Metric:** {sr.optimal_metric:.2f}")
            lines.append(f"- **Robustness:** {robustness_str}")
            lines.append(f"- **Sensitivity Slope:** {sr.sensitivity_slope:.4f}")
            lines.append("")

        return lines

    @staticmethod
    def _format_interaction_section(
        interaction_results: List[InteractionResult],
    ) -> List[str]:
        """Format 2D interaction analysis section."""
        lines = []
        lines.append("## Parameter Interaction Analysis")
        lines.append("")

        for ir in interaction_results:
            lines.append(f"### {ir.param1_name} × {ir.param2_name} → {ir.metric_name}")
            lines.append("")
            lines.append(f"- **Peak Value:** {ir.peak_value:.2f}")
            lines.append(
                f"- **Peak Parameters:** "
                f"{ir.param1_name}={ir.peak_params[0]:.3f}, "
                f"{ir.param2_name}={ir.peak_params[1]:.3f}"
            )
            lines.append(f"- **Correlation:** {ir.correlation:.3f}")
            lines.append("")

        return lines

    @staticmethod
    def _format_monte_carlo_section(
        monte_carlo_result: MonteCarloResult,
    ) -> List[str]:
        """Format Monte Carlo robustness analysis section."""
        lines = []
        lines.append("## Monte Carlo Robustness Analysis")
        lines.append("")
        lines.append(f"- **Samples:** {monte_carlo_result.n_samples}")
        lines.append(
            f"- **Perturbation Std:** {monte_carlo_result.perturbation_std:.2%}"
        )
        lines.append("")
        lines.append("### Sharpe Ratio Distribution")
        lines.append("")
        lines.append(
            f"- **Mean:** {monte_carlo_result.mean_sharpe:.2f} "
            f"(±{monte_carlo_result.std_sharpe:.2f})"
        )
        lines.append(
            f"- **Percentiles:** "
            f"5%={monte_carlo_result.p5_sharpe:.2f}, "
            f"25%={monte_carlo_result.p25_sharpe:.2f}, "
            f"50%={monte_carlo_result.p50_sharpe:.2f}, "
            f"75%={monte_carlo_result.p75_sharpe:.2f}, "
            f"95%={monte_carlo_result.p95_sharpe:.2f}"
        )
        lines.append(
            f"- **Robustness Score:** {monte_carlo_result.robustness_score:.2f}"
        )
        lines.append("")
        return lines

    @staticmethod
    def _format_recommendations(
        results: List[OptimizationResult],
        sensitivity_results: Optional[List[SensitivityResult]],
        walkforward_report: Optional[WalkForwardReport],
        monte_carlo_result: Optional[MonteCarloResult],
    ) -> List[str]:
        """Format parameter recommendations section."""
        lines = []
        lines.append("## Parameter Recommendations")
        lines.append("")

        # Best from backtest
        valid_results = [r for r in results if r.is_valid()]
        if valid_results:
            best_result = max(valid_results, key=lambda r: r.sharpe_ratio)
            lines.append("### Best from Backtest Analysis")
            lines.append("")
            lines.append(
                f"**Parameters:** "
                f"{', '.join(f'{k}={v:.2f}' for k, v in best_result.parameters.items())}"
            )
            lines.append("")
            lines.append(f"**Metrics:**")
            lines.append(f"- Sharpe Ratio: {best_result.sharpe_ratio:.2f}")
            lines.append(f"- Max Drawdown: {best_result.max_drawdown:.2%}")
            lines.append(f"- Total Return: {best_result.total_return:.2%}")
            lines.append(f"- Win Rate: {best_result.win_rate:.2%}")
            lines.append("")

        # Best from walk-forward
        if walkforward_report:
            lines.append("### Best from Walk-Forward Validation")
            lines.append("")
            lines.append(
                f"**Parameters:** "
                f"{', '.join(f'{k}={v:.2f}' for k, v in walkforward_report.best_os_params.items())}"
            )
            lines.append("")
            lines.append(
                f"Out-of-Sample Sharpe: {walkforward_report.best_os_sharpe:.2f}"
            )
            lines.append("")

        # Robust parameters (if available)
        if sensitivity_results:
            robust_params = [sr for sr in sensitivity_results if sr.is_robust]
            if robust_params:
                lines.append("### Robust Parameters (Insensitive)")
                lines.append("")
                for sr in robust_params:
                    lines.append(
                        f"- **{sr.parameter_name}:** {sr.optimal_value:.3f} "
                        f"(robust to variations)"
                    )
                lines.append("")

        return lines

    @staticmethod
    def _format_results_table(
        results: List[OptimizationResult], max_rows: int = 10
    ) -> List[str]:
        """Format results as markdown table."""
        lines = []

        valid_results = sorted(
            [r for r in results if r.is_valid()],
            key=lambda r: r.sharpe_ratio,
            reverse=True,
        )[:max_rows]

        if not valid_results:
            lines.append("No valid results to display")
            return lines

        # Header with parameter names
        header_cols = list(valid_results[0].parameters.keys())
        header_cols += [
            "Sharpe",
            "Return",
            "Drawdown",
            "Win%",
            "Trades",
        ]
        lines.append("| " + " | ".join(header_cols) + " |")
        lines.append("| " + " | ".join(["---"] * len(header_cols)) + " |")

        # Rows
        for result in valid_results:
            row_vals = []
            for param in valid_results[0].parameters.keys():
                row_vals.append(f"{result.parameters[param]:.2f}")
            row_vals.append(f"{result.sharpe_ratio:.2f}")
            row_vals.append(f"{result.total_return:.2%}")
            row_vals.append(f"{result.max_drawdown:.2%}")
            row_vals.append(f"{result.win_rate:.1%}")
            row_vals.append(f"{result.num_trades}")
            lines.append("| " + " | ".join(row_vals) + " |")

        return lines
