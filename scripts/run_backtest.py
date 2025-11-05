#!/usr/bin/env python3
"""CLI runner for historical backtesting.

Execute backtests with configurable parameters and generate reports.

Usage:
    python scripts/run_backtest.py                    # Run with defaults
    python scripts/run_backtest.py --config custom.yaml
    python scripts/run_backtest.py --start-date 2025-01-01 --end-date 2025-06-30
    python scripts/run_backtest.py --initial-capital 50000 --position-size-pct 0.3
    python scripts/run_backtest.py --output-format json --output-file results.json

Per docs/design.md §3.3 (Testing Strategy, System Tests)
and T-009 Acceptance Criteria.
"""

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

import yaml

from src.backtest.backtest_engine import BacktestConfig, BacktestEngine
from src.backtest.performance_metrics import PerformanceMetricsCalculator
from src.utils.logging import logger


def load_config_file(config_path: str) -> dict:
    """Load configuration from YAML file.

    Args:
        config_path: Path to config/backtest.yaml

    Returns:
        Dict with backtest configuration

    Raises:
        FileNotFoundError: If config file doesn't exist
        yaml.YAMLError: If YAML parsing fails
    """
    path = Path(config_path)

    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(path, "r") as f:
        config = yaml.safe_load(f)

    if not config or "backtest" not in config:
        raise ValueError("Invalid config file: missing 'backtest' section")

    return config["backtest"]


def parse_arguments() -> argparse.Namespace:
    """Parse command-line arguments.

    Returns:
        Parsed arguments
    """
    parser = argparse.ArgumentParser(
        description="Historical strategy backtesting for pairs trading",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/run_backtest.py
  python scripts/run_backtest.py --config config/backtest.yaml
  python scripts/run_backtest.py --start-date 2025-01-01 --end-date 2025-06-30
  python scripts/run_backtest.py --initial-capital 50000 --position-size-pct 0.3
  python scripts/run_backtest.py --output-format json --output-file results.json
        """,
    )

    # Configuration
    parser.add_argument(
        "--config",
        type=str,
        default="config/backtest.yaml",
        help="Path to backtest config file (default: config/backtest.yaml)",
    )

    # Date range
    parser.add_argument(
        "--start-date",
        type=str,
        help="Backtest start date (YYYY-MM-DD format)",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        help="Backtest end date (YYYY-MM-DD format)",
    )

    # Capital
    parser.add_argument(
        "--initial-capital",
        type=float,
        help="Initial capital in USDT",
    )

    # Position sizing
    parser.add_argument(
        "--position-size-pct",
        type=float,
        help="Position size as % of balance (0.0-1.0)",
    )

    # Transaction costs
    parser.add_argument(
        "--fees-pct",
        type=float,
        help="Transaction fees percentage (default: 0.001 = 0.1%)",
    )
    parser.add_argument(
        "--slippage-pct",
        type=float,
        help="Slippage percentage (default: 0.0005 = 0.05%)",
    )

    # Strategy parameters
    parser.add_argument(
        "--zscore-entry",
        type=float,
        help="Z-score entry threshold",
    )
    parser.add_argument(
        "--zscore-exit",
        type=float,
        help="Z-score exit threshold",
    )
    parser.add_argument(
        "--lookback-period",
        type=int,
        help="Price lookback period (number of ticks)",
    )
    parser.add_argument(
        "--min-correlation",
        type=float,
        help="Minimum correlation threshold (0.0-1.0)",
    )

    # Reporting
    parser.add_argument(
        "--output-format",
        type=str,
        choices=["text", "json", "csv"],
        default="text",
        help="Output format (default: text)",
    )
    parser.add_argument(
        "--output-file",
        type=str,
        help="Output file path (default: stdout)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Verbose logging",
    )

    return parser.parse_args()


def merge_configs(base_config: dict, cli_args: argparse.Namespace) -> dict:
    """Merge base config with CLI argument overrides.

    Args:
        base_config: Config loaded from YAML file
        cli_args: Parsed command-line arguments

    Returns:
        Merged configuration dict
    """
    config = base_config.copy()

    # Date range overrides
    if cli_args.start_date:
        config.setdefault("date_range", {})
        config["date_range"]["start_date"] = cli_args.start_date

    if cli_args.end_date:
        config.setdefault("date_range", {})
        config["date_range"]["end_date"] = cli_args.end_date

    # Capital overrides
    if cli_args.initial_capital:
        config["initial_balance"] = cli_args.initial_capital

    # Position sizing overrides
    if cli_args.position_size_pct:
        config.setdefault("position_sizing", {})
        config["position_sizing"]["size_pct"] = cli_args.position_size_pct

    # Transaction cost overrides
    if cli_args.fees_pct or cli_args.slippage_pct:
        config.setdefault("transaction_costs", {})
        if cli_args.fees_pct:
            config["transaction_costs"]["fees_pct"] = cli_args.fees_pct
        if cli_args.slippage_pct:
            config["transaction_costs"]["slippage_pct"] = cli_args.slippage_pct

    # Strategy parameter overrides
    if any(
        [
            cli_args.zscore_entry,
            cli_args.zscore_exit,
            cli_args.lookback_period,
            cli_args.min_correlation,
        ]
    ):
        config.setdefault("strategy", {})

        if cli_args.zscore_entry:
            config["strategy"]["zscore_entry"] = cli_args.zscore_entry
        if cli_args.zscore_exit:
            config["strategy"]["zscore_exit"] = cli_args.zscore_exit
        if cli_args.lookback_period:
            config["strategy"]["lookback_period"] = cli_args.lookback_period
        if cli_args.min_correlation:
            config["strategy"]["min_correlation"] = cli_args.min_correlation

    return config


def build_backtest_config(config_dict: dict) -> BacktestConfig:
    """Build BacktestConfig from configuration dict.

    Args:
        config_dict: Configuration dictionary

    Returns:
        BacktestConfig object

    Raises:
        ValueError: If configuration is invalid
    """
    # Extract date range
    date_range = config_dict.get("date_range", {})
    start_date_str = date_range.get("start_date", "2025-01-01")
    end_date_str = date_range.get("end_date", "2025-11-05")

    start_date = datetime.strptime(start_date_str, "%Y-%m-%d")
    end_date = datetime.strptime(end_date_str, "%Y-%m-%d")

    # Extract pair
    pair = tuple(config_dict.get("pair", ["BTCUSDT", "ETHUSDT"]))

    # Extract capital
    initial_balance = config_dict.get("initial_balance", 10000.0)

    # Extract position sizing
    position_sizing = config_dict.get("position_sizing", {})
    position_size_pct = position_sizing.get("size_pct", 0.5)

    # Extract transaction costs
    tx_costs = config_dict.get("transaction_costs", {})
    fees_pct = tx_costs.get("fees_pct", 0.001)
    slippage_pct = tx_costs.get("slippage_pct", 0.0005)

    # Extract strategy parameters
    strategy_params = config_dict.get("strategy", {})

    return BacktestConfig(
        pair=pair,
        start_date=start_date,
        end_date=end_date,
        initial_balance=initial_balance,
        position_size_pct=position_size_pct,
        fees_pct=fees_pct,
        slippage_pct=slippage_pct,
        strategy_params=strategy_params,
    )


async def run_backtest(config: BacktestConfig) -> dict:
    """Run backtest engine.

    Args:
        config: BacktestConfig

    Returns:
        Results dict with report and metrics

    Raises:
        Exception: If backtest fails
    """
    logger.info(
        f"Starting backtest: {config.pair[0]} vs {config.pair[1]} "
        f"from {config.start_date.date()} to {config.end_date.date()}"
    )

    # Create and run engine
    engine = BacktestEngine(config)
    report = await engine.run()

    # Calculate metrics
    calculator = PerformanceMetricsCalculator(report)
    metrics = calculator.generate_full_metrics()

    logger.info(f"Backtest complete: {report.total_trades} trades executed")

    return {
        "report": report,
        "metrics": metrics,
        "calculator": calculator,
    }


def format_text_output(result: dict) -> str:
    """Format results as human-readable text.

    Args:
        result: Results dict from run_backtest

    Returns:
        Formatted text report
    """
    report = result["report"]
    metrics = result["metrics"]
    calculator = result["calculator"]

    text = report.summary()

    # Add detailed metrics
    text += "\n\nDetailed Metrics:\n"
    text += f"  Annualized Return:    {metrics['annualized_return'] * 100:>8.2f}%\n"
    text += f"  Sharpe Ratio:         {metrics['sharpe_ratio']:>8.2f}\n"
    text += f"  Sortino Ratio:        {metrics['sortino_ratio']:>8.2f}\n"
    text += f"  Max Drawdown:         {metrics['max_drawdown'] * 100:>8.2f}%\n"
    text += f"  Calmar Ratio:         {metrics['calmar_ratio']:>8.2f}\n"
    text += f"  Recovery Factor:      {metrics['recovery_factor']:>8.2f}\n"
    text += f"  Max Consecutive Wins: {metrics['consecutive_wins']:>8d}\n"
    text += f"  Max Consecutive Loss: {metrics['consecutive_losses']:>8d}\n"
    text += f"  Largest Win:          ${metrics['largest_win']:>10,.2f}\n"
    text += f"  Largest Loss:         ${metrics['largest_loss']:>10,.2f}\n"
    text += f"  Avg Win:              ${metrics['avg_win']:>10,.2f}\n"
    text += f"  Avg Loss:             ${metrics['avg_loss']:>10,.2f}\n"
    text += f"  Expectancy:           ${metrics['expectancy']:>10,.2f}\n"

    return text


def format_json_output(result: dict) -> str:
    """Format results as JSON.

    Args:
        result: Results dict from run_backtest

    Returns:
        JSON string
    """
    report = result["report"]
    metrics = result["metrics"]

    # Convert datetimes to strings for JSON serialization
    metrics_copy = metrics.copy()
    for key in ["period_start", "period_end", "max_drawdown_start", "max_drawdown_end"]:
        if key in metrics_copy and isinstance(metrics_copy[key], datetime):
            metrics_copy[key] = metrics_copy[key].isoformat()

    output = {
        "config": {
            "pair": report.config.pair,
            "start_date": report.config.start_date.isoformat(),
            "end_date": report.config.end_date.isoformat(),
            "initial_balance": report.config.initial_balance,
            "position_size_pct": report.config.position_size_pct,
            "fees_pct": report.config.fees_pct,
            "slippage_pct": report.config.slippage_pct,
        },
        "metrics": metrics_copy,
        "summary": {
            "final_balance": report.final_balance,
            "total_return": report.total_return,
            "total_trades": report.total_trades,
            "winning_trades": report.winning_trades,
            "losing_trades": report.losing_trades,
            "win_rate": report.win_rate,
        },
    }

    return json.dumps(output, indent=2)


async def main():
    """Main entry point."""
    args = parse_arguments()

    try:
        # Load and merge configs
        base_config = load_config_file(args.config)
        config_dict = merge_configs(base_config, args)

        # Build BacktestConfig
        backtest_config = build_backtest_config(config_dict)

        # Run backtest
        result = await run_backtest(backtest_config)

        # Format output
        if args.output_format == "text":
            output = format_text_output(result)
        elif args.output_format == "json":
            output = format_json_output(result)
        else:
            output = format_text_output(result)

        # Write output
        if args.output_file:
            output_path = Path(args.output_file)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, "w") as f:
                f.write(output)
            logger.info(f"Report saved to {args.output_file}")
        else:
            print(output)

        return 0

    except Exception as e:
        logger.error(f"Backtest failed: {e}", exc_info=True)
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    sys.exit(exit_code)
