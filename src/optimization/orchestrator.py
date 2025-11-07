"""Orchestrator for running backtests with different parameter sets.

Responsibilities:
- Execute backtests for multiple parameter combinations
- Aggregate and normalize results
- Handle parallel execution and error handling
- Compute Pareto frontier (non-dominated solutions)

Per docs/design_t011_parameter_optimization.md §4.2
"""

import asyncio
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import pandas as pd

from src.backtest.backtest_engine import BacktestConfig, BacktestEngine
from src.backtest.performance_metrics import PerformanceMetricsCalculator
from src.data.db import get_db_pool
from src.optimization.results import OptimizationResult
from src.utils.logging import logger


class BacktestOrchestrator:
    """Orchestrates backtest runs for parameter sets and aggregates results."""

    def __init__(self, max_concurrent: int = 4):
        """Initialize orchestrator.

        Args:
            max_concurrent: Maximum concurrent backtests (limited by database I/O)
        """
        self.max_concurrent = max_concurrent
        self.results: List[OptimizationResult] = []

    async def run_parameter_set(
        self,
        parameter_set: Dict[str, float],
        pair: Tuple[str, str],
        start_date: datetime,
        end_date: datetime,
        initial_balance: float = 10000.0,
        position_size_pct: float = 0.5,
        fees_pct: float = 0.001,
        slippage_pct: float = 0.0005,
    ) -> OptimizationResult:
        """Run single backtest with given parameters.

        Args:
            parameter_set: Dict with optimization parameters
            pair: Tuple of (symbol1, symbol2)
            start_date: Backtest start date
            end_date: Backtest end date
            initial_balance: Starting capital
            position_size_pct: Position size as % of balance per leg
            fees_pct: Transaction fees percentage
            slippage_pct: Slippage percentage

        Returns:
            OptimizationResult with backtest metrics
        """
        try:
            # Create backtest configuration
            config = BacktestConfig(
                pair=pair,
                start_date=start_date,
                end_date=end_date,
                initial_balance=initial_balance,
                position_size_pct=position_size_pct,
                fees_pct=fees_pct,
                slippage_pct=slippage_pct,
                strategy_params=parameter_set.copy(),
            )
            config.validate()

            # Get database pool
            pool = await get_db_pool()

            # Run backtest
            engine = BacktestEngine(config, pool)
            report = await engine.execute()

            # Calculate metrics
            metrics_calc = PerformanceMetricsCalculator(report)
            sharpe = metrics_calc.calculate_sharpe_ratio()
            drawdown = metrics_calc.calculate_max_drawdown()
            annual_return = metrics_calc.calculate_annualized_return()
            sortino = metrics_calc.calculate_sortino_ratio()
            calmar = metrics_calc.calculate_calmar_ratio()
            recovery = metrics_calc.calculate_recovery_factor()
            win_rate = metrics_calc.calculate_win_rate()
            profit_factor = metrics_calc.calculate_profit_factor()

            trades = report.trades
            consecutive_wins = max(
                (t.realized_pnl > 0 for t in trades),
                default=0,
            )
            consecutive_losses = max(
                (t.realized_pnl < 0 for t in trades),
                default=0,
            )

            trade_returns = [
                t.realized_pnl / t.entry_price / t.quantity
                for t in trades
                if t.quantity > 0
            ]
            avg_trade_return = (
                sum(trade_returns) / len(trade_returns) if trade_returns else 0.0
            )
            std_trade_return = (
                (
                    sum((r - avg_trade_return) ** 2 for r in trade_returns)
                    / len(trade_returns)
                )
                ** 0.5
                if trade_returns and len(trade_returns) > 1
                else 0.0
            )

            winning_trades = [t for t in trades if t.realized_pnl > 0]
            losing_trades = [t for t in trades if t.realized_pnl < 0]

            largest_win = (
                max(t.realized_pnl for t in winning_trades) if winning_trades else 0.0
            )
            largest_loss = (
                min(t.realized_pnl for t in losing_trades) if losing_trades else 0.0
            )

            # Create result
            result = OptimizationResult(
                parameters=parameter_set.copy(),
                sharpe_ratio=sharpe,
                max_drawdown=drawdown,
                win_rate=win_rate,
                profit_factor=profit_factor,
                total_return=report.total_return,
                annual_return=annual_return,
                sortino_ratio=sortino,
                calmar_ratio=calmar,
                recovery_factor=recovery,
                consecutive_wins=int(consecutive_wins),
                consecutive_losses=int(consecutive_losses),
                num_trades=len(trades),
                avg_trade_return=avg_trade_return,
                std_trade_return=std_trade_return,
                largest_win=largest_win,
                largest_loss=largest_loss,
                backtest_start_date=start_date,
                backtest_end_date=end_date,
            )

            logger.info(
                f"Backtest completed: params={parameter_set}, "
                f"sharpe={sharpe:.2f}, return={report.total_return:.2%}"
            )
            return result

        except Exception as e:
            logger.error(f"Backtest failed for params={parameter_set}: {e}")
            return OptimizationResult(
                parameters=parameter_set.copy(),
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
                backtest_start_date=start_date,
                backtest_end_date=end_date,
                error_message=str(e),
            )

    async def run_backtest_set(
        self,
        parameter_sets: List[Dict[str, float]],
        pair: Tuple[str, str],
        start_date: datetime,
        end_date: datetime,
        initial_balance: float = 10000.0,
        position_size_pct: float = 0.5,
    ) -> List[OptimizationResult]:
        """Run backtests for multiple parameter sets concurrently.

        Args:
            parameter_sets: List of parameter dictionaries
            pair: Trading pair tuple
            start_date: Backtest start date
            end_date: Backtest end date
            initial_balance: Starting capital
            position_size_pct: Position size percentage

        Returns:
            List of OptimizationResult objects
        """
        logger.info(
            f"Starting batch backtest: {len(parameter_sets)} parameter sets, "
            f"max_concurrent={self.max_concurrent}"
        )

        results = []
        semaphore = asyncio.Semaphore(self.max_concurrent)

        async def _run_with_semaphore(params):
            async with semaphore:
                return await self.run_parameter_set(
                    params,
                    pair,
                    start_date,
                    end_date,
                    initial_balance,
                    position_size_pct,
                )

        # Run backtests concurrently
        tasks = [_run_with_semaphore(params) for params in parameter_sets]
        results = await asyncio.gather(*tasks)

        self.results.extend(results)
        logger.info(
            f"Batch backtest completed: {len(results)} results, "
            f"{sum(1 for r in results if r.is_valid())} valid"
        )

        return results

    def aggregate_results(
        self, results: Optional[List[OptimizationResult]] = None
    ) -> pd.DataFrame:
        """Aggregate results into pandas DataFrame for analysis.

        Args:
            results: List of OptimizationResult. If None, uses self.results

        Returns:
            DataFrame with parameters and metrics
        """
        if results is None:
            results = self.results

        if not results:
            logger.warning("No results to aggregate")
            return pd.DataFrame()

        # Flatten results to rows
        rows = []
        for result in results:
            row = result.parameters.copy()
            row.update(
                {
                    "sharpe_ratio": result.sharpe_ratio,
                    "max_drawdown": result.max_drawdown,
                    "win_rate": result.win_rate,
                    "profit_factor": result.profit_factor,
                    "total_return": result.total_return,
                    "annual_return": result.annual_return,
                    "sortino_ratio": result.sortino_ratio,
                    "calmar_ratio": result.calmar_ratio,
                    "recovery_factor": result.recovery_factor,
                    "consecutive_wins": result.consecutive_wins,
                    "consecutive_losses": result.consecutive_losses,
                    "num_trades": result.num_trades,
                    "avg_trade_return": result.avg_trade_return,
                    "std_trade_return": result.std_trade_return,
                    "largest_win": result.largest_win,
                    "largest_loss": result.largest_loss,
                    "has_error": result.error_message is not None,
                }
            )
            rows.append(row)

        df = pd.DataFrame(rows)
        logger.info(f"Aggregated {len(df)} results into DataFrame")
        return df

    def find_pareto_frontier(
        self,
        results: Optional[pd.DataFrame] = None,
        objectives: Optional[Dict[str, str]] = None,
    ) -> pd.DataFrame:
        """Find Pareto frontier (non-dominated solutions).

        A solution is non-dominated if no other solution is better in all objectives.

        Args:
            results: DataFrame with optimization results. If None, calls aggregate_results()
            objectives: Dict of {metric_name → 'max'|'min'}
                       e.g., {'sharpe_ratio': 'max', 'max_drawdown': 'min'}
                       If None, uses {'sharpe_ratio': 'max', 'max_drawdown': 'min'}

        Returns:
            DataFrame subset with Pareto frontier solutions
        """
        if results is None:
            results = self.aggregate_results()

        if results.empty:
            return results

        if objectives is None:
            objectives = {
                "sharpe_ratio": "max",
                "max_drawdown": "min",
            }

        # Filter valid results only
        valid_results = results[~results["has_error"]].copy()

        if valid_results.empty:
            logger.warning("No valid results for Pareto frontier")
            return valid_results

        # Identify Pareto frontier
        frontier_mask = pd.Series(True, index=valid_results.index)

        for idx, row in valid_results.iterrows():
            for other_idx, other_row in valid_results.iterrows():
                if idx == other_idx:
                    continue

                # Check if other_row dominates row
                dominated = True
                for metric, direction in objectives.items():
                    if direction == "max":
                        if other_row[metric] <= row[metric]:
                            dominated = False
                            break
                    else:  # min
                        if other_row[metric] >= row[metric]:
                            dominated = False
                            break

                if dominated:
                    frontier_mask[idx] = False
                    break

        frontier = valid_results[frontier_mask]
        logger.info(
            f"Found Pareto frontier: {len(frontier)} of {len(valid_results)} solutions"
        )
        return frontier
