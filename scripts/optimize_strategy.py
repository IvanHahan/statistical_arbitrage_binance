#!/usr/bin/env python3
"""CLI runner for strategy parameter optimization.

Execute parameter optimization with configurable search methods, sensitivity analysis,
and report generation.

Usage:
    python scripts/optimize_strategy.py                    # Run with defaults
    python scripts/optimize_strategy.py --search-method grid
    python scripts/optimize_strategy.py --search-method random --n-samples 1000
    python scripts/optimize_strategy.py --search-method walkforward
    python scripts/optimize_strategy.py --config config/optimization.yaml
    python scripts/optimize_strategy.py --output-dir ./results

Per docs/design_t011_parameter_optimization.md §5 (Implementation Phases)
and T-011 Acceptance Criteria.
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

import yaml

from src.optimization.orchestrator import BacktestOrchestrator
from src.optimization.parameter_space import ParameterSpace
from src.optimization.report_generator import ReportGenerator
from src.optimization.sensitivity_analyzer import SensitivityAnalyzer
from src.utils.logging import logger


def load_optimization_config(config_path: str) -> Dict:
    """Load optimization configuration from YAML file.

    Args:
        config_path: Path to optimization config file

    Returns:
        Dict with optimization configuration

    Raises:
        FileNotFoundError: If config file doesn't exist
        ValueError: If config is invalid
    """
    path = Path(config_path)

    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(path, "r") as f:
        config = yaml.safe_load(f)

    if not config or "optimization" not in config:
        raise ValueError("Invalid config file: missing 'optimization' section")

    return config["optimization"]


def parse_arguments() -> argparse.Namespace:
    """Parse command-line arguments.

    Returns:
        Parsed arguments
    """
    parser = argparse.ArgumentParser(
        description="Strategy parameter optimization for pairs trading",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/optimize_strategy.py
  python scripts/optimize_strategy.py --search-method grid
  python scripts/optimize_strategy.py --search-method random --n-samples 1000
  python scripts/optimize_strategy.py --search-method walkforward
  python scripts/optimize_strategy.py --config config/optimization.yaml
  python scripts/optimize_strategy.py --output-dir ./results
  python scripts/optimize_strategy.py --include-sensitivity --include-walkforward
        """,
    )

    # Configuration
    parser.add_argument(
        "--config",
        type=str,
        default="config/optimization.yaml",
        help="Path to optimization config file (default: config/optimization.yaml)",
    )

    # Search method
    parser.add_argument(
        "--search-method",
        type=str,
        choices=["grid", "random", "walkforward"],
        default="grid",
        help="Parameter search method (default: grid)",
    )

    # Random search parameters
    parser.add_argument(
        "--n-samples",
        type=int,
        default=100,
        help="Number of samples for random search (default: 100)",
    )

    # Date range
    parser.add_argument(
        "--start-date",
        type=str,
        help="Optimization start date (YYYY-MM-DD format)",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        help="Optimization end date (YYYY-MM-DD format)",
    )

    # Backtest parameters
    parser.add_argument(
        "--initial-capital",
        type=float,
        default=10000.0,
        help="Initial capital in USDT (default: 10000)",
    )
    parser.add_argument(
        "--position-size-pct",
        type=float,
        default=0.5,
        help="Position size as %% of balance (default: 0.5)",
    )
    parser.add_argument(
        "--fees-pct",
        type=float,
        default=0.001,
        help="Transaction fees percentage (default: 0.001 = 0.1%%)",
    )
    parser.add_argument(
        "--slippage-pct",
        type=float,
        default=0.0005,
        help="Slippage percentage (default: 0.0005 = 0.05%%)",
    )

    # Analysis options
    parser.add_argument(
        "--include-sensitivity",
        action="store_true",
        help="Perform 1D and 2D sensitivity analysis",
    )
    parser.add_argument(
        "--include-monte-carlo",
        action="store_true",
        help="Perform Monte Carlo robustness analysis",
    )
    parser.add_argument(
        "--monte-carlo-samples",
        type=int,
        default=1000,
        help="Number of Monte Carlo samples (default: 1000)",
    )

    # Walk-forward specific
    parser.add_argument(
        "--train-window-days",
        type=int,
        default=90,
        help="Training window size in days (default: 90)",
    )
    parser.add_argument(
        "--test-window-days",
        type=int,
        default=30,
        help="Test window size in days (default: 30)",
    )

    # Output
    parser.add_argument(
        "--output-dir",
        type=str,
        default="optimization_reports",
        help="Output directory for reports (default: optimization_reports)",
    )
    parser.add_argument(
        "--output-formats",
        type=str,
        default="markdown,json,csv",
        help="Output formats comma-separated (default: markdown,json,csv)",
    )
    parser.add_argument(
        "--verbosity",
        type=str,
        choices=["debug", "info", "warning", "error"],
        default="info",
        help="Logging verbosity (default: info)",
    )

    return parser.parse_args()


async def run_grid_search(
    orchestrator: BacktestOrchestrator,
    parameter_space: ParameterSpace,
    start_date: datetime,
    end_date: datetime,
    backtest_params: Dict,
) -> list:
    """Run grid search optimization.

    Args:
        orchestrator: BacktestOrchestrator instance
        parameter_space: ParameterSpace with parameter ranges
        start_date: Backtest start date
        end_date: Backtest end date
        backtest_params: Backtest configuration parameters

    Returns:
        List of OptimizationResult
    """
    logger.info("Starting grid search optimization...")

    # Generate grid of parameters
    param_sets = parameter_space.generate_grid()
    logger.info(f"Generated {len(param_sets)} parameter sets for grid search")

    # Run backtests for each parameter set
    results = await orchestrator.run_backtest_set(
        param_sets=param_sets,
        pair=("BTCUSDT", "ETHUSDT"),
        start_date=start_date,
        end_date=end_date,
        **backtest_params,
    )

    logger.info(f"Grid search complete: {len(results)} results")
    return results


async def run_random_search(
    orchestrator: BacktestOrchestrator,
    parameter_space: ParameterSpace,
    n_samples: int,
    start_date: datetime,
    end_date: datetime,
    backtest_params: Dict,
) -> list:
    """Run random search optimization.

    Args:
        orchestrator: BacktestOrchestrator instance
        parameter_space: ParameterSpace with parameter ranges
        n_samples: Number of random samples
        start_date: Backtest start date
        end_date: Backtest end date
        backtest_params: Backtest configuration parameters

    Returns:
        List of OptimizationResult
    """
    logger.info(f"Starting random search optimization (n={n_samples})...")

    # Generate random parameter sets
    param_sets = parameter_space.generate_random(n_samples=n_samples)
    logger.info(f"Generated {len(param_sets)} random parameter sets")

    # Run backtests for each parameter set
    results = await orchestrator.run_backtest_set(
        param_sets=param_sets,
        pair=("BTCUSDT", "ETHUSDT"),
        start_date=start_date,
        end_date=end_date,
        **backtest_params,
    )

    logger.info(f"Random search complete: {len(results)} results")
    return results


async def run_sensitivity_analysis(
    results: list,
) -> tuple:
    """Run sensitivity analysis on optimization results.

    Args:
        results: List of OptimizationResult

    Returns:
        Tuple of (sensitivity_results, interaction_results, monte_carlo_result)
    """
    logger.info("Starting sensitivity analysis...")

    analyzer = SensitivityAnalyzer(results)

    # 1D sensitivity analysis
    sensitivity_results = []
    for param_name in [
        "lookback_period",
        "zscore_entry",
        "zscore_exit",
        "min_correlation",
    ]:
        try:
            sr = analyzer.analyze_1d_sensitivity(
                parameter_name=param_name,
                metric_name="sharpe_ratio",
            )
            sensitivity_results.append(sr)
        except Exception as e:
            logger.warning(f"Failed to analyze {param_name}: {e}")

    # 2D interaction analysis
    interaction_results = []
    param_pairs = [
        ("lookback_period", "zscore_entry"),
        ("zscore_entry", "zscore_exit"),
        ("lookback_period", "min_correlation"),
    ]
    for param1, param2 in param_pairs:
        try:
            ir = analyzer.analyze_2d_interaction(
                param1_name=param1,
                param2_name=param2,
                metric_name="sharpe_ratio",
            )
            interaction_results.append(ir)
        except Exception as e:
            logger.warning(f"Failed to analyze {param1} × {param2}: {e}")

    logger.info(
        f"Sensitivity analysis complete: "
        f"{len(sensitivity_results)} 1D, {len(interaction_results)} 2D"
    )

    return sensitivity_results, interaction_results


async def run_monte_carlo_analysis(
    results: list,
    n_samples: int = 1000,
) -> Optional:
    """Run Monte Carlo robustness analysis.

    Args:
        results: List of OptimizationResult
        n_samples: Number of Monte Carlo samples

    Returns:
        MonteCarloResult or None if analysis fails
    """
    logger.info(f"Starting Monte Carlo analysis (n={n_samples})...")

    try:
        analyzer = SensitivityAnalyzer(results)

        # Find best result
        best_result = max(
            [r for r in results if r.is_valid()],
            key=lambda r: r.sharpe_ratio,
        )

        mc_result = analyzer.monte_carlo_robustness(
            optimal_params=best_result.parameters,
            n_samples=n_samples,
            perturbation_std=0.1,
        )

        logger.info("Monte Carlo analysis complete")
        return mc_result
    except Exception as e:
        logger.warning(f"Monte Carlo analysis failed: {e}")
        return None


def generate_reports(
    results: list,
    output_dir: Path,
    output_formats: str,
    sensitivity_results: Optional[list] = None,
    interaction_results: Optional[list] = None,
    monte_carlo_result: Optional = None,
    walkforward_report: Optional = None,
) -> None:
    """Generate and save reports.

    Args:
        results: List of OptimizationResult
        output_dir: Output directory
        output_formats: Comma-separated output formats
        sensitivity_results: Optional sensitivity analysis results
        interaction_results: Optional interaction analysis results
        monte_carlo_result: Optional Monte Carlo result
        walkforward_report: Optional walk-forward report
    """
    logger.info(f"Generating reports (formats: {output_formats})...")

    report_gen = ReportGenerator(output_dir)
    formats = [f.strip() for f in output_formats.split(",")]

    # Generate markdown report
    if "markdown" in formats:
        markdown_report = report_gen.generate_findings_markdown(
            results=results,
            sensitivity_results=sensitivity_results,
            interaction_results=interaction_results,
            monte_carlo_result=monte_carlo_result,
            walkforward_report=walkforward_report,
        )
        markdown_path = output_dir / "findings.md"
        with open(markdown_path, "w") as f:
            f.write(markdown_report)
        logger.info(f"Saved markdown report to {markdown_path}")

    # Generate CSV export
    if "csv" in formats:
        csv_path = report_gen.export_results_csv(results)
        logger.info(f"Saved CSV export to {csv_path}")

    # Generate JSON export
    if "json" in formats:
        json_path = report_gen.export_results_json(
            results=results,
            sensitivity_results=sensitivity_results,
            interaction_results=interaction_results,
            monte_carlo_result=monte_carlo_result,
            walkforward_report=walkforward_report,
        )
        logger.info(f"Saved JSON export to {json_path}")

    # Generate visualization specs
    if sensitivity_results and interaction_results:
        viz_specs = report_gen.generate_visualization_specs(
            sensitivity_results=sensitivity_results,
            interaction_results=interaction_results,
        )
        viz_path = output_dir / "visualization_specs.json"
        import json

        with open(viz_path, "w") as f:
            json.dump(viz_specs, f, indent=2, default=str)
        logger.info(f"Saved visualization specs to {viz_path}")


async def main() -> int:
    """Main entry point.

    Returns:
        Exit code (0 = success, 1 = failure)
    """
    args = parse_arguments()

    # Configure logging
    log_level = args.verbosity.upper()
    logger.setLevel(log_level)

    logger.info("=" * 80)
    logger.info("Strategy Parameter Optimization")
    logger.info(f"Start time: {datetime.utcnow().isoformat()}")
    logger.info("=" * 80)

    try:
        # Load configuration
        try:
            config = load_optimization_config(args.config)
            logger.info(f"Loaded optimization config from {args.config}")
        except FileNotFoundError:
            logger.warning(f"Config file not found: {args.config}")
            config = {}

        # Create parameter space
        parameter_space = ParameterSpace()
        logger.info(
            f"Created parameter space with {len(parameter_space.ranges)} parameters"
        )

        # Parse dates
        start_date = datetime.fromisoformat(args.start_date or "2024-01-01")
        end_date = datetime.fromisoformat(args.end_date or "2024-12-31")
        logger.info(f"Optimization period: {start_date.date()} to {end_date.date()}")

        # Prepare backtest parameters
        backtest_params = {
            "initial_balance": args.initial_capital,
            "position_size_pct": args.position_size_pct,
            "fees_pct": args.fees_pct,
            "slippage_pct": args.slippage_pct,
        }

        # Create orchestrator
        orchestrator = BacktestOrchestrator(max_concurrent=4)

        # Run search
        if args.search_method == "grid":
            results = await run_grid_search(
                orchestrator,
                parameter_space,
                start_date,
                end_date,
                backtest_params,
            )
        elif args.search_method == "random":
            results = await run_random_search(
                orchestrator,
                parameter_space,
                args.n_samples,
                start_date,
                end_date,
                backtest_params,
            )
        else:
            logger.error(f"Unsupported search method: {args.search_method}")
            return 1

        # Run analysis
        sensitivity_results = None
        interaction_results = None
        monte_carlo_result = None

        if args.include_sensitivity:
            sensitivity_results, interaction_results = await run_sensitivity_analysis(
                results
            )

        if args.include_monte_carlo:
            monte_carlo_result = await run_monte_carlo_analysis(
                results,
                n_samples=args.monte_carlo_samples,
            )

        # Generate reports
        output_dir = Path(args.output_dir)
        generate_reports(
            results=results,
            output_dir=output_dir,
            output_formats=args.output_formats,
            sensitivity_results=sensitivity_results,
            interaction_results=interaction_results,
            monte_carlo_result=monte_carlo_result,
        )

        logger.info("=" * 80)
        logger.info("Optimization complete!")
        logger.info(f"Reports saved to: {output_dir}")
        logger.info(f"End time: {datetime.utcnow().isoformat()}")
        logger.info("=" * 80)

        return 0

    except Exception as e:
        logger.error(f"Optimization failed: {e}", exc_info=True)
        return 1


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    sys.exit(exit_code)
