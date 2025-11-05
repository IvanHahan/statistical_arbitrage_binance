"""Unit tests for performance metrics calculator.

Tests cover:
- Sharpe ratio calculation (annualized)
- Maximum drawdown calculation
- Returns and Calmar ratio
- Win rate and profit factor
- Trade statistics (average, consecutive wins/losses)

Per docs/design.md §3.3 (Testing Strategy)
and methodology.md §7 (Test Coverage).
"""

from datetime import datetime, timedelta

import pytest

from src.backtest.backtest_engine import (
    BacktestConfig,
    BacktestReport,
    BacktestSnapshot,
    SimulatedTrade,
)
from src.backtest.performance_metrics import PerformanceMetricsCalculator


class TestPerformanceMetricsCalculator:
    """Test PerformanceMetricsCalculator."""

    def _create_test_report(
        self,
        initial_balance: float = 10000.0,
        snapshots: list = None,
        trades: list = None,
    ) -> BacktestReport:
        """Helper to create test report."""
        config = BacktestConfig(
            pair=("BTCUSDT", "ETHUSDT"),
            start_date=datetime(2025, 1, 1),
            end_date=datetime(2025, 12, 31),
            initial_balance=initial_balance,
            strategy_params={
                "lookback_period": 50,
                "zscore_entry": 2.0,
                "zscore_exit": 0.5,
                "min_correlation": 0.7,
            },
        )

        if snapshots is None:
            snapshots = []
        if trades is None:
            trades = []

        return BacktestReport(
            config=config,
            trades=trades,
            snapshots=snapshots,
            initial_balance=initial_balance,
            execution_duration_seconds=10.0,
        )

    def test_calculator_initialization(self):
        """Test calculator initialization."""
        report = self._create_test_report()
        calculator = PerformanceMetricsCalculator(report)

        assert calculator.report == report
        assert calculator.snapshots == []

    def test_annualized_return_empty_snapshots(self):
        """Test annualized return with no snapshots."""
        report = self._create_test_report()
        calculator = PerformanceMetricsCalculator(report)

        annual_return = calculator.calculate_annualized_return()

        assert annual_return == 0.0

    def test_annualized_return_positive(self):
        """Test annualized return calculation."""
        # 10% return over 1 year
        snapshots = [
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 1),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 12, 31),
                cash_balance=5500.0,
                equity_value=5500.0,
                total_portfolio_value=11000.0,
            ),
        ]

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        annual_return = calculator.calculate_annualized_return()

        # Should be approximately 10% over 1 year
        assert annual_return == pytest.approx(0.10, abs=0.01)

    def test_daily_returns_calculation(self):
        """Test daily returns calculation."""
        snapshots = [
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 1),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 2),
                cash_balance=5050.0,
                equity_value=5050.0,
                total_portfolio_value=10100.0,  # 1% daily return
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 3),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,  # -1% daily return
            ),
        ]

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        daily_returns = calculator.calculate_daily_returns()

        assert len(daily_returns) == 2
        assert daily_returns[0] == pytest.approx(0.01, rel=1e-6)
        assert daily_returns[1] == pytest.approx(-0.01, abs=1e-3)

    def test_sharpe_ratio_calculation(self):
        """Test Sharpe ratio calculation."""
        # Create snapshots with consistent 1% daily returns
        snapshots = []
        portfolio_value = 10000.0

        for i in range(252):  # 1 year of trading days
            snapshots.append(
                BacktestSnapshot(
                    timestamp=datetime(2025, 1, 1) + timedelta(days=i),
                    cash_balance=portfolio_value / 2,
                    equity_value=portfolio_value / 2,
                    total_portfolio_value=portfolio_value,
                )
            )

            if i < 251:
                portfolio_value *= 1.001  # 0.1% daily return

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        sharpe = calculator.calculate_sharpe_ratio()

        # With consistent returns and low volatility, Sharpe should be positive and high
        assert sharpe > 0.0

    def test_sharpe_ratio_empty(self):
        """Test Sharpe ratio with insufficient data."""
        report = self._create_test_report()
        calculator = PerformanceMetricsCalculator(report)

        sharpe = calculator.calculate_sharpe_ratio()

        assert sharpe == 0.0

    def test_sortino_ratio_calculation(self):
        """Test Sortino ratio calculation."""
        # Create snapshots with mixed returns
        snapshots = []
        portfolio_value = 10000.0

        for i in range(100):
            snapshots.append(
                BacktestSnapshot(
                    timestamp=datetime(2025, 1, 1) + timedelta(days=i),
                    cash_balance=portfolio_value / 2,
                    equity_value=portfolio_value / 2,
                    total_portfolio_value=portfolio_value,
                )
            )

            if i % 2 == 0:
                portfolio_value *= 1.01  # 1% up
            else:
                portfolio_value *= 0.995  # 0.5% down

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        sortino = calculator.calculate_sortino_ratio()

        # Sortino should be positive
        assert sortino > 0.0

    def test_max_drawdown_calculation(self):
        """Test maximum drawdown calculation."""
        snapshots = [
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 1),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 2),
                cash_balance=6000.0,
                equity_value=6000.0,
                total_portfolio_value=12000.0,  # Peak
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 3),
                cash_balance=4200.0,
                equity_value=4200.0,
                total_portfolio_value=8400.0,  # Drawdown: (8400-12000)/12000 = -30%
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 4),
                cash_balance=5500.0,
                equity_value=5500.0,
                total_portfolio_value=11000.0,  # Partial recovery
            ),
        ]

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        max_dd, dd_start, dd_end = calculator.calculate_max_drawdown()

        assert max_dd == pytest.approx(-0.30, rel=1e-3)
        assert dd_start == datetime(2025, 1, 2)
        assert dd_end == datetime(2025, 1, 3)

    def test_max_drawdown_no_decline(self):
        """Test max drawdown with only gains."""
        snapshots = [
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 1),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 2),
                cash_balance=5500.0,
                equity_value=5500.0,
                total_portfolio_value=11000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 3),
                cash_balance=6000.0,
                equity_value=6000.0,
                total_portfolio_value=12000.0,
            ),
        ]

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        max_dd, _, _ = calculator.calculate_max_drawdown()

        assert max_dd == pytest.approx(0.0, abs=1e-6)

    def test_drawdown_duration(self):
        """Test drawdown duration calculation."""
        snapshots = [
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 1),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 2),
                cash_balance=6000.0,
                equity_value=6000.0,
                total_portfolio_value=12000.0,  # Peak
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 3),
                cash_balance=5400.0,
                equity_value=5400.0,
                total_portfolio_value=10800.0,  # Drawdown
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 4),
                cash_balance=5200.0,
                equity_value=5200.0,
                total_portfolio_value=10400.0,  # Drawdown
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 5),
                cash_balance=6000.0,
                equity_value=6000.0,
                total_portfolio_value=12000.0,  # Recovered
            ),
        ]

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        duration, start, end = calculator.calculate_drawdown_duration()

        # Drawdown from Jan 2 to Jan 4 = 2 days
        assert duration == 2
        assert start == datetime(2025, 1, 3)  # First drawdown point

    def test_calmar_ratio(self):
        """Test Calmar ratio calculation."""
        # 20% annual return, 50% max drawdown
        snapshots = [
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 1),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 2),
                cash_balance=7500.0,
                equity_value=7500.0,
                total_portfolio_value=15000.0,  # Peak
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 3),
                cash_balance=3750.0,
                equity_value=3750.0,
                total_portfolio_value=7500.0,  # -50% drawdown
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 12, 31),
                cash_balance=6000.0,
                equity_value=6000.0,
                total_portfolio_value=12000.0,  # 20% return for year
            ),
        ]

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        calmar = calculator.calculate_calmar_ratio()

        # With 20% annual return and -50% max drawdown
        # Calmar should be 0.20 / 0.50 = 0.40
        assert calmar == pytest.approx(0.40, rel=1e-2)

    def test_recovery_factor(self):
        """Test recovery factor calculation."""
        # Profit of 2000, max drawdown of 1000
        snapshots = [
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 1),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 2),
                cash_balance=7500.0,
                equity_value=7500.0,
                total_portfolio_value=15000.0,  # Peak
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 3),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,  # Drawdown: -5000
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 12, 31),
                cash_balance=6000.0,
                equity_value=6000.0,
                total_portfolio_value=12000.0,  # Final: +2000 profit
            ),
        ]

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        recovery = calculator.calculate_recovery_factor()

        # Profit of 2000, max_dd is -1/3, so max_dd_dollars = 10000/3 ≈ 3333
        # recovery = 2000 / 3333 ≈ 0.60
        assert recovery > 0.0

    def test_drawdown_curve(self):
        """Test drawdown curve generation."""
        snapshots = [
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 1),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 2),
                cash_balance=5500.0,
                equity_value=5500.0,
                total_portfolio_value=11000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 3),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
        ]

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        curve = calculator.calculate_drawdown_curve()

        assert len(curve) == 3
        assert curve[0][1] == pytest.approx(0.0, abs=1e-6)  # No drawdown initially
        assert curve[1][1] == pytest.approx(0.0, abs=1e-6)  # Still at peak
        assert curve[2][1] < 0.0  # Drawdown in final snapshot

    def test_equity_curve(self):
        """Test equity curve generation."""
        snapshots = [
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 1),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 2),
                cash_balance=5500.0,
                equity_value=5500.0,
                total_portfolio_value=11000.0,
            ),
        ]

        report = self._create_test_report(snapshots=snapshots)
        calculator = PerformanceMetricsCalculator(report)

        curve = calculator.calculate_equity_curve()

        assert len(curve) == 2
        assert curve[0] == (datetime(2025, 1, 1), 10000.0)
        assert curve[1] == (datetime(2025, 1, 2), 11000.0)

    def test_max_consecutive_wins(self):
        """Test consecutive wins calculation."""
        trades = [
            SimulatedTrade(realized_pnl=100.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=50.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-30.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=75.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=60.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=40.0, status="CLOSED"),
        ]

        report = self._create_test_report(trades=trades)
        calculator = PerformanceMetricsCalculator(report)

        max_wins = calculator.calculate_max_consecutive_wins()

        assert max_wins == 3  # Last 3 trades are wins

    def test_max_consecutive_losses(self):
        """Test consecutive losses calculation."""
        trades = [
            SimulatedTrade(realized_pnl=100.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-30.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-20.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-10.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=75.0, status="CLOSED"),
        ]

        report = self._create_test_report(trades=trades)
        calculator = PerformanceMetricsCalculator(report)

        max_losses = calculator.calculate_max_consecutive_losses()

        assert max_losses == 3  # 3 consecutive losses

    def test_largest_win_loss(self):
        """Test largest win and loss calculation."""
        trades = [
            SimulatedTrade(realized_pnl=150.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=50.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-100.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=75.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-25.0, status="CLOSED"),
        ]

        report = self._create_test_report(trades=trades)
        calculator = PerformanceMetricsCalculator(report)

        largest_win = calculator.calculate_largest_win()
        largest_loss = calculator.calculate_largest_loss()

        assert largest_win == 150.0
        assert largest_loss == pytest.approx(-100.0, rel=1e-6)

    def test_average_win_loss(self):
        """Test average win and loss calculation."""
        trades = [
            SimulatedTrade(realized_pnl=100.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=50.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-20.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-10.0, status="CLOSED"),
        ]

        report = self._create_test_report(trades=trades)
        calculator = PerformanceMetricsCalculator(report)

        avg_win = calculator.calculate_avg_win()
        avg_loss = calculator.calculate_avg_loss()

        # Average of [100, 50] = 75
        assert avg_win == pytest.approx(75.0, rel=1e-6)
        # Average of [-20, -10] = -15
        assert avg_loss == pytest.approx(-15.0, rel=1e-6)

    def test_expectancy(self):
        """Test expectancy calculation."""
        # 60% win rate, avg win = 100, avg loss = -50
        # expectancy = 0.6 * 100 + 0.4 * (-50) = 60 - 20 = 40
        trades = [
            SimulatedTrade(realized_pnl=100.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=100.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=100.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-50.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-50.0, status="CLOSED"),
        ]

        report = self._create_test_report(trades=trades)
        calculator = PerformanceMetricsCalculator(report)

        expectancy = calculator.calculate_expectancy()

        assert expectancy == pytest.approx(40.0, rel=1e-6)

    def test_full_metrics_generation(self):
        """Test full metrics generation."""
        snapshots = [
            BacktestSnapshot(
                timestamp=datetime(2025, 1, 1),
                cash_balance=5000.0,
                equity_value=5000.0,
                total_portfolio_value=10000.0,
            ),
            BacktestSnapshot(
                timestamp=datetime(2025, 12, 31),
                cash_balance=5500.0,
                equity_value=5500.0,
                total_portfolio_value=11000.0,
            ),
        ]

        trades = [
            SimulatedTrade(realized_pnl=100.0, status="CLOSED"),
            SimulatedTrade(realized_pnl=-50.0, status="CLOSED"),
        ]

        report = self._create_test_report(snapshots=snapshots, trades=trades)
        calculator = PerformanceMetricsCalculator(report)

        metrics = calculator.generate_full_metrics()

        # Verify all expected keys are present
        assert "total_return" in metrics
        assert "annualized_return" in metrics
        assert "sharpe_ratio" in metrics
        assert "max_drawdown" in metrics
        assert "win_rate" in metrics
        assert "profit_factor" in metrics
        assert "total_trades" in metrics
        assert metrics["total_trades"] == 2
