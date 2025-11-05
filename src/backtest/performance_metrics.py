"""Performance metrics calculator for backtest analysis.

Responsibilities:
- Calculate Sharpe ratio (annualized, 252 trading days)
- Calculate maximum drawdown
- Calculate returns, Calmar ratio, other metrics
- Compute win rate, profit factor, average trade metrics
- Support filtering and aggregation

Per docs/design.md §3.3 (Testing Strategy)
and T-009 Acceptance Criteria.
"""

from datetime import datetime
from typing import List, Tuple

import numpy as np

from src.backtest.backtest_engine import BacktestReport


class PerformanceMetricsCalculator:
    """Calculate comprehensive performance metrics from backtest execution."""

    def __init__(self, report: BacktestReport):
        """Initialize metrics calculator.

        Args:
            report: BacktestReport with trades and snapshots
        """
        self.report = report
        self.snapshots = report.snapshots

    def calculate_annualized_return(self) -> float:
        """Calculate annualized return percentage.

        Formula:
            annual_return = (final_value / initial_value) ^ (365.25 / days) - 1

        Returns:
            Annualized return as decimal (e.g., 0.15 = 15%)
        """
        if not self.snapshots or len(self.snapshots) < 2:
            return 0.0

        days = (self.snapshots[-1].timestamp - self.snapshots[0].timestamp).days
        if days == 0:
            return self.report.total_return

        total_return = self.report.total_return
        years = days / 365.25

        # (1 + total_return) ^ (1 / years) - 1
        if total_return <= -1.0:
            return -1.0

        annualized = (1 + total_return) ** (1 / years) - 1
        return max(-1.0, annualized)  # Cap at -100%

    def calculate_daily_returns(self) -> List[float]:
        """Calculate daily returns from snapshots.

        Returns:
            List of daily returns as decimals
        """
        if not self.snapshots or len(self.snapshots) < 2:
            return []

        daily_returns = []
        for i in range(1, len(self.snapshots)):
            prev_value = self.snapshots[i - 1].total_portfolio_value
            curr_value = self.snapshots[i].total_portfolio_value

            if prev_value > 0:
                daily_return = (curr_value - prev_value) / prev_value
                daily_returns.append(daily_return)

        return daily_returns

    def calculate_sharpe_ratio(self, risk_free_rate: float = 0.0) -> float:
        """Calculate Sharpe ratio (annualized, 252 trading days).

        Formula:
            sharpe = (mean_return - risk_free_rate) / std_dev_return * sqrt(252)

        Assumes:
            - 252 trading days per year
            - Risk-free rate is provided (default 0%)

        Args:
            risk_free_rate: Annual risk-free rate (e.g., 0.02 = 2%)

        Returns:
            Annualized Sharpe ratio
        """
        daily_returns = self.calculate_daily_returns()

        if not daily_returns or len(daily_returns) < 2:
            return 0.0

        mean_return = np.mean(daily_returns)
        std_return = np.std(daily_returns)

        if std_return == 0:
            return 0.0

        # Annualize: daily Sharpe * sqrt(252)
        daily_risk_free = risk_free_rate / 252.0
        sharpe = ((mean_return - daily_risk_free) / std_return) * np.sqrt(252)

        return float(sharpe)

    def calculate_sortino_ratio(self, target_return: float = 0.0) -> float:
        """Calculate Sortino ratio (downside deviation only).

        Formula:
            sortino = (mean_return - target_return) / downside_std * sqrt(252)

        Where downside_std only considers returns below target.

        Args:
            target_return: Target return threshold (default 0%)

        Returns:
            Annualized Sortino ratio
        """
        daily_returns = self.calculate_daily_returns()

        if not daily_returns or len(daily_returns) < 2:
            return 0.0

        mean_return = np.mean(daily_returns)

        # Calculate downside deviation (only negative returns)
        daily_target = target_return / 252.0
        downside_returns = [r - daily_target for r in daily_returns if r < daily_target]

        if not downside_returns:
            return 0.0

        downside_std = np.std(downside_returns)

        if downside_std == 0:
            return 0.0

        sortino = ((mean_return - daily_target) / downside_std) * np.sqrt(252)
        return float(sortino)

    def calculate_max_drawdown(self) -> Tuple[float, datetime, datetime]:
        """Calculate maximum drawdown (peak-to-trough decline).

        Formula:
            drawdown = (current_value - peak_value) / peak_value
            max_drawdown = min(drawdown)

        Returns:
            Tuple of (max_drawdown_pct, peak_time, trough_time)
        """
        if not self.snapshots:
            return 0.0, datetime.utcnow(), datetime.utcnow()

        portfolio_values = [s.total_portfolio_value for s in self.snapshots]
        timestamps = [s.timestamp for s in self.snapshots]

        # Track running maximum
        running_max = np.maximum.accumulate(portfolio_values)
        drawdown = (portfolio_values - running_max) / running_max

        # Find maximum drawdown
        min_idx = np.argmin(drawdown)
        max_dd = drawdown[min_idx]

        # Find corresponding peak (running max at min_idx)
        peak_idx = np.argmax(running_max[: min_idx + 1])
        peak_time = timestamps[peak_idx]
        trough_time = timestamps[min_idx]

        return float(max_dd), peak_time, trough_time

    def calculate_drawdown_duration(self) -> Tuple[int, datetime, datetime]:
        """Calculate longest drawdown duration (days from peak to recovery).

        Returns:
            Tuple of (duration_days, drawdown_start, recovery_time)
        """
        if not self.snapshots or len(self.snapshots) < 2:
            return 0, datetime.utcnow(), datetime.utcnow()

        portfolio_values = [s.total_portfolio_value for s in self.snapshots]
        timestamps = [s.timestamp for s in self.snapshots]

        running_max = np.maximum.accumulate(portfolio_values)

        # Find periods where value < running_max (drawdown)
        in_drawdown = portfolio_values < running_max
        max_dd_duration = 0
        current_dd_start = None
        longest_dd_start = None
        longest_dd_end = None

        for i, is_drawdown in enumerate(in_drawdown):
            if is_drawdown:
                if current_dd_start is None:
                    current_dd_start = i
            else:
                if current_dd_start is not None:
                    dd_duration = i - current_dd_start
                    if dd_duration > max_dd_duration:
                        max_dd_duration = dd_duration
                        longest_dd_start = current_dd_start
                        longest_dd_end = i
                    current_dd_start = None

        if (
            current_dd_start is not None
            and len(in_drawdown) - current_dd_start > max_dd_duration
        ):
            longest_dd_start = current_dd_start
            longest_dd_end = len(in_drawdown)

        if longest_dd_start is None:
            return 0, datetime.utcnow(), datetime.utcnow()

        start_time = timestamps[longest_dd_start]
        end_time = timestamps[min(longest_dd_end, len(timestamps) - 1)]
        duration_days = (end_time - start_time).days

        return duration_days, start_time, end_time

    def calculate_calmar_ratio(self) -> float:
        """Calculate Calmar ratio (annual return / max drawdown).

        Formula:
            calmar = annual_return / abs(max_drawdown)

        Returns:
            Calmar ratio
        """
        max_dd, _, _ = self.calculate_max_drawdown()

        if max_dd == 0 or abs(max_dd) < 1e-6:
            return 0.0

        annual_return = self.calculate_annualized_return()
        calmar = annual_return / abs(max_dd)

        return float(calmar)

    def calculate_recovery_factor(self) -> float:
        """Calculate Recovery Factor (total profit / max drawdown).

        Formula:
            recovery_factor = total_profit / abs(max_drawdown_dollars)

        Returns:
            Recovery factor
        """
        if not self.snapshots:
            return 0.0

        total_profit = self.report.final_balance - self.report.initial_balance
        max_dd, _, _ = self.calculate_max_drawdown()

        if max_dd == 0:
            return 0.0

        # Convert max_dd percentage to dollars
        max_dd_dollars = abs(max_dd) * self.report.initial_balance

        if max_dd_dollars == 0:
            return 0.0

        recovery_factor = total_profit / max_dd_dollars
        return float(recovery_factor)

    def calculate_drawdown_curve(self) -> List[Tuple[datetime, float]]:
        """Calculate drawdown at each snapshot.

        Returns:
            List of (timestamp, drawdown_pct) tuples
        """
        if not self.snapshots:
            return []

        portfolio_values = [s.total_portfolio_value for s in self.snapshots]
        running_max = np.maximum.accumulate(portfolio_values)
        drawdown = (portfolio_values - running_max) / running_max

        return [
            (self.snapshots[i].timestamp, float(dd)) for i, dd in enumerate(drawdown)
        ]

    def calculate_equity_curve(self) -> List[Tuple[datetime, float]]:
        """Get equity curve (portfolio value over time).

        Returns:
            List of (timestamp, portfolio_value) tuples
        """
        return [(s.timestamp, s.total_portfolio_value) for s in self.snapshots]

    def calculate_monthly_returns(self) -> dict:
        """Calculate returns by month.

        Returns:
            Dict with keys "YYYY-MM" and values (return_pct, trades)
        """
        monthly = {}

        for i, snapshot in enumerate(self.snapshots):
            month_key = snapshot.timestamp.strftime("%Y-%m")

            if month_key not in monthly:
                monthly[month_key] = {
                    "start_value": snapshot.total_portfolio_value,
                    "end_value": snapshot.total_portfolio_value,
                    "trades": 0,
                }
            else:
                monthly[month_key]["end_value"] = snapshot.total_portfolio_value

        # Calculate monthly returns
        result = {}
        for month, data in monthly.items():
            start = data["start_value"]
            end = data["end_value"]

            if start > 0:
                monthly_return = (end - start) / start
                result[month] = monthly_return

        return result

    def calculate_max_consecutive_wins(self) -> int:
        """Calculate longest streak of consecutive winning trades.

        Returns:
            Number of consecutive winning trades
        """
        if not self.report.trades:
            return 0

        max_streak = 0
        current_streak = 0

        for trade in self.report.trades:
            if trade.realized_pnl and trade.realized_pnl > 0:
                current_streak += 1
                max_streak = max(max_streak, current_streak)
            else:
                current_streak = 0

        return max_streak

    def calculate_max_consecutive_losses(self) -> int:
        """Calculate longest streak of consecutive losing trades.

        Returns:
            Number of consecutive losing trades
        """
        if not self.report.trades:
            return 0

        max_streak = 0
        current_streak = 0

        for trade in self.report.trades:
            if trade.realized_pnl and trade.realized_pnl < 0:
                current_streak += 1
                max_streak = max(max_streak, current_streak)
            else:
                current_streak = 0

        return max_streak

    def calculate_largest_win(self) -> float:
        """Get largest winning trade.

        Returns:
            Largest P&L from a single trade
        """
        if not self.report.trades:
            return 0.0

        winning_trades = [t.realized_pnl for t in self.report.trades if t.realized_pnl]
        return max(winning_trades) if winning_trades else 0.0

    def calculate_largest_loss(self) -> float:
        """Get largest losing trade.

        Returns:
            Smallest P&L from a single trade (most negative)
        """
        if not self.report.trades:
            return 0.0

        losing_trades = [t.realized_pnl for t in self.report.trades if t.realized_pnl]
        return min(losing_trades) if losing_trades else 0.0

    def calculate_avg_win(self) -> float:
        """Calculate average winning trade size.

        Returns:
            Average P&L from winning trades
        """
        if not self.report.trades:
            return 0.0

        winning_trades = [
            t.realized_pnl
            for t in self.report.trades
            if t.realized_pnl and t.realized_pnl > 0
        ]

        return np.mean(winning_trades) if winning_trades else 0.0

    def calculate_avg_loss(self) -> float:
        """Calculate average losing trade size.

        Returns:
            Average P&L from losing trades (as negative)
        """
        if not self.report.trades:
            return 0.0

        losing_trades = [
            t.realized_pnl
            for t in self.report.trades
            if t.realized_pnl and t.realized_pnl < 0
        ]

        return np.mean(losing_trades) if losing_trades else 0.0

    def calculate_expectancy(self) -> float:
        """Calculate expectancy (average trade P&L weighted by probability).

        Formula:
            expectancy = (win_rate * avg_win) + ((1 - win_rate) * avg_loss)

        Returns:
            Expected value per trade
        """
        if not self.report.trades:
            return 0.0

        win_rate = self.report.win_rate
        avg_win = self.calculate_avg_win()
        avg_loss = self.calculate_avg_loss()

        expectancy = (win_rate * avg_win) + ((1 - win_rate) * avg_loss)
        return float(expectancy)

    def generate_full_metrics(self) -> dict:
        """Generate all performance metrics in a single dict.

        Returns:
            Dict with all calculated metrics
        """
        max_dd, dd_start, dd_end = self.calculate_max_drawdown()
        dd_duration, dd_dur_start, dd_dur_end = self.calculate_drawdown_duration()

        metrics = {
            "period_start": self.snapshots[0].timestamp if self.snapshots else None,
            "period_end": self.snapshots[-1].timestamp if self.snapshots else None,
            "initial_balance": self.report.initial_balance,
            "final_balance": self.report.final_balance,
            "total_return": self.report.total_return,
            "annualized_return": self.calculate_annualized_return(),
            "sharpe_ratio": self.calculate_sharpe_ratio(),
            "sortino_ratio": self.calculate_sortino_ratio(),
            "max_drawdown": max_dd,
            "max_drawdown_start": dd_start,
            "max_drawdown_end": dd_end,
            "max_drawdown_duration_days": dd_duration,
            "max_drawdown_duration_start": dd_dur_start,
            "max_drawdown_duration_end": dd_dur_end,
            "calmar_ratio": self.calculate_calmar_ratio(),
            "recovery_factor": self.calculate_recovery_factor(),
            "total_trades": self.report.total_trades,
            "winning_trades": self.report.winning_trades,
            "losing_trades": self.report.losing_trades,
            "win_rate": self.report.win_rate,
            "profit_factor": self.report.profit_factor,
            "avg_trade_pnl": self.report.avg_trade_pnl,
            "largest_win": self.calculate_largest_win(),
            "largest_loss": self.calculate_largest_loss(),
            "avg_win": self.calculate_avg_win(),
            "avg_loss": self.calculate_avg_loss(),
            "expectancy": self.calculate_expectancy(),
            "consecutive_wins": self.calculate_max_consecutive_wins(),
            "consecutive_losses": self.calculate_max_consecutive_losses(),
            "gross_profit": self.report.gross_profit,
            "gross_loss": self.report.gross_loss,
            "total_commission": self.report.total_commission,
        }

        return metrics
