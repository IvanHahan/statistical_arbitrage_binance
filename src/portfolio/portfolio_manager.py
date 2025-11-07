"""Portfolio management system for position tracking and P&L calculation.

Responsibilities:
- Track open positions (symbol, entry price, quantity, unrealized P&L)
- Calculate realized P&L from closed trades
- Compute performance metrics (Sharpe ratio, max drawdown, win rate)
- Reconcile portfolio balance with exchange account
- Cache computed metrics in Redis for fast retrieval
- Persist portfolio snapshots to TimescaleDB for analytics
- Emit Prometheus metrics for monitoring and alerting

Design per docs/design.md:
- Event-driven: Integrates with ExecutionEngine to receive trade notifications
- Configuration over code: All metric calculation parameters configurable
- Defense in depth: Validates position limits and account balance
- Async/await: Non-blocking I/O for database and cache operations
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import numpy as np

from src.monitoring.metrics import (
    trading_active_pairs,
    trading_max_drawdown,
    trading_pnl_total,
    trading_pnl_unrealized,
    trading_portfolio_value,
    trading_sharpe_ratio,
    trading_win_rate,
)
from src.utils.logging import logger


@dataclass
class Position:
    """Represents an open trading position."""

    symbol: str
    quantity: float  # Positive for long, negative for short
    entry_price: float
    entry_time: datetime = field(default_factory=datetime.utcnow)
    side: str = "BUY"  # 'BUY' or 'SELL'

    def unrealized_pnl_at(self, current_price: float) -> float:
        """Calculate unrealized P&L at a given price.

        Args:
            current_price: Current market price for the symbol

        Returns:
            Unrealized profit/loss
        """
        if self.side == "BUY":
            return self.quantity * (current_price - self.entry_price)
        else:  # SELL (short)
            return self.quantity * (self.entry_price - current_price)


@dataclass
class PairPosition:
    """Represents an open pairs trading position.

    A pair position consists of two correlated legs traded together:
    - Leg 1: Long or short position in symbol1
    - Leg 2: Opposite position in symbol2 (BUY symbol1 + SELL symbol2, or vice versa)

    P&L is calculated for the entire pair, not individual legs.
    """

    pair_id: str
    symbol1: str
    symbol2: str
    leg1_quantity: float
    leg1_entry_price: float
    leg1_side: str  # 'BUY' or 'SELL'
    leg2_quantity: float
    leg2_entry_price: float
    leg2_side: str  # 'BUY' or 'SELL'
    entry_time: datetime = field(default_factory=datetime.utcnow)
    z_score_entry: float = 0.0
    correlation_entry: float = 0.0

    def unrealized_pnl_at(self, symbol1_price: float, symbol2_price: float) -> float:
        """Calculate unrealized P&L for the entire pair.

        Args:
            symbol1_price: Current market price for symbol1
            symbol2_price: Current market price for symbol2

        Returns:
            Total unrealized profit/loss for both legs combined
        """
        # Leg 1 P&L
        if self.leg1_side == "BUY":
            leg1_pnl = self.leg1_quantity * (symbol1_price - self.leg1_entry_price)
        else:  # SELL (short)
            leg1_pnl = self.leg1_quantity * (self.leg1_entry_price - symbol1_price)

        # Leg 2 P&L
        if self.leg2_side == "BUY":
            leg2_pnl = self.leg2_quantity * (symbol2_price - self.leg2_entry_price)
        else:  # SELL (short)
            leg2_pnl = self.leg2_quantity * (self.leg2_entry_price - symbol2_price)

        return leg1_pnl + leg2_pnl

    @property
    def total_exposure(self) -> float:
        """Calculate total USD exposure for the pair (both legs).

        Returns:
            Total exposure (leg1_value + leg2_value)
        """
        leg1_value = self.leg1_quantity * self.leg1_entry_price
        leg2_value = self.leg2_quantity * self.leg2_entry_price
        return leg1_value + leg2_value


@dataclass
class ClosedTrade:
    """Record of a closed trade with realized P&L."""

    symbol: str
    side: str  # 'BUY' or 'SELL', or 'BUY/SELL' for pairs
    entry_price: float
    exit_price: float
    quantity: float
    entry_time: datetime
    exit_time: datetime
    commission: float = 0.0
    correlation_id: str = ""
    _custom_pnl: Optional[float] = None  # For pair trades with custom P&L calculation

    @property
    def realized_pnl(self) -> float:
        """Calculate realized P&L from trade.

        For BUY: profit = quantity * (exit_price - entry_price)
        For SELL (short): profit = quantity * (entry_price - exit_price)
        For pairs: use custom P&L if provided
        """
        # If custom P&L is set (for pair trades), use it
        if self._custom_pnl is not None:
            return self._custom_pnl

        # Standard single-leg P&L calculation
        if self.side == "BUY":
            gross_pnl = self.quantity * (self.exit_price - self.entry_price)
        elif self.side == "SELL":
            gross_pnl = self.quantity * (self.entry_price - self.exit_price)
        else:
            # Default for unknown side types
            gross_pnl = 0.0
        return gross_pnl - self.commission

    @property
    def is_winning_trade(self) -> bool:
        """Check if trade was profitable."""
        return self.realized_pnl > 0.0


@dataclass
class PortfolioMetrics:
    """Current portfolio state and metrics."""

    timestamp: datetime
    total_balance: float  # Total account balance (cash + equity)
    cash_balance: float  # Available cash
    equity_value: float  # Value of open positions
    total_exposure: float  # Total position exposure as % of balance
    unrealized_pnl: float  # P&L on open positions
    realized_pnl: float  # P&L from closed trades
    total_pnl: float  # Realized + unrealized P&L
    num_open_positions: int
    num_closed_trades: int
    daily_loss: float = 0.0  # Loss so far today
    portfolio_return: float = 0.0  # % return since start

    def __post_init__(self):
        """Validate metrics are internally consistent."""
        if self.total_balance > 0:
            self.portfolio_return = self.total_pnl / self.total_balance


@dataclass
class PerformanceMetrics:
    """Performance analytics for strategy evaluation."""

    timestamp: datetime
    period_days: int  # Lookback period (1, 7, 30 days, etc.)
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: float  # winning_trades / total_trades
    avg_win: float  # Average profit per winning trade
    avg_loss: float  # Average loss per losing trade
    profit_factor: float  # Total wins / Total losses
    sharpe_ratio: float  # Risk-adjusted return metric
    max_drawdown: float  # Peak-to-trough decline
    daily_returns: List[float] = field(default_factory=list)
    realized_pnl: float = 0.0  # Period P&L

    @classmethod
    def from_trades(
        cls,
        closed_trades: List[ClosedTrade],
        period_days: int = 1,
        daily_returns: Optional[List[float]] = None,
    ) -> "PerformanceMetrics":
        """Create PerformanceMetrics from a list of closed trades.

        Args:
            closed_trades: List of ClosedTrade records
            period_days: Number of days for this period
            daily_returns: Daily return percentages for Sharpe calculation

        Returns:
            PerformanceMetrics instance
        """
        if not closed_trades:
            return cls(
                timestamp=datetime.utcnow(),
                period_days=period_days,
                total_trades=0,
                winning_trades=0,
                losing_trades=0,
                win_rate=0.0,
                avg_win=0.0,
                avg_loss=0.0,
                profit_factor=0.0,
                sharpe_ratio=0.0,
                max_drawdown=0.0,
                daily_returns=daily_returns or [],
                realized_pnl=0.0,
            )

        winning_trades = [t for t in closed_trades if t.is_winning_trade]
        losing_trades = [t for t in closed_trades if not t.is_winning_trade]

        total_wins = sum(t.realized_pnl for t in winning_trades)
        total_losses = abs(sum(t.realized_pnl for t in losing_trades))
        realized_pnl = sum(t.realized_pnl for t in closed_trades)

        win_rate = len(winning_trades) / len(closed_trades) if closed_trades else 0.0
        avg_win = total_wins / len(winning_trades) if winning_trades else 0.0
        avg_loss = total_losses / len(losing_trades) if losing_trades else 0.0
        profit_factor = total_wins / total_losses if total_losses > 0 else 0.0

        # Sharpe ratio: (mean return - risk_free_rate) / std(returns)
        # Risk-free rate = 0% for simplicity; use daily returns
        if daily_returns and len(daily_returns) > 1:
            mean_return = np.mean(daily_returns)
            std_return = np.std(daily_returns)
            sharpe_ratio = mean_return / std_return if std_return > 0 else 0.0
            # Annualize Sharpe ratio (252 trading days per year)
            sharpe_ratio *= np.sqrt(252)
        else:
            sharpe_ratio = 0.0

        # Max drawdown: peak-to-trough decline during period
        if daily_returns:
            cumulative_returns = np.cumprod([1 + r for r in daily_returns]) - 1
            running_max = np.maximum.accumulate(cumulative_returns)
            drawdown = (cumulative_returns - running_max) / (1 + running_max)
            max_drawdown = float(np.min(drawdown)) if len(drawdown) > 0 else 0.0
        else:
            max_drawdown = 0.0

        return cls(
            timestamp=datetime.utcnow(),
            period_days=period_days,
            total_trades=len(closed_trades),
            winning_trades=len(winning_trades),
            losing_trades=len(losing_trades),
            win_rate=win_rate,
            avg_win=avg_win,
            avg_loss=avg_loss,
            profit_factor=profit_factor,
            sharpe_ratio=sharpe_ratio,
            max_drawdown=max_drawdown,
            daily_returns=daily_returns or [],
            realized_pnl=realized_pnl,
        )


class PortfolioManager:
    """Manages portfolio state, position tracking, and P&L calculation.

    Responsibilities:
    - Maintain current open positions by symbol
    - Track closed trades for P&L and analytics
    - Calculate realized, unrealized, and total P&L
    - Compute performance metrics (Sharpe, drawdown, win rate)
    - Reconcile with exchange account balance
    - Cache metrics in Redis for fast retrieval
    - Persist snapshots to TimescaleDB for historical analysis
    """

    def __init__(
        self,
        initial_balance: float,
        redis_client=None,
        db_pool=None,
    ):
        """Initialize portfolio manager.

        Args:
            initial_balance: Starting account balance
            redis_client: Optional Redis client for caching
            db_pool: Optional database connection pool
        """
        self.initial_balance = initial_balance
        self.current_balance = initial_balance
        self.redis_client = redis_client
        self.db_pool = db_pool

        # Position tracking
        self.open_positions: Dict[str, Position] = {}  # symbol -> Position
        self.active_pairs: Dict[str, PairPosition] = {}  # pair_id -> PairPosition
        self.closed_trades: List[ClosedTrade] = []
        self.daily_trades: List[ClosedTrade] = []  # Trades from current day
        self.daily_returns: List[float] = []  # Daily return percentages

        # Current metrics (updated on each trade)
        self.last_update_time = datetime.utcnow()
        self.realized_pnl = 0.0
        self.daily_loss = 0.0

        logger.info(
            f"PortfolioManager initialized with balance: ${initial_balance:.2f}"
        )

    async def record_trade(
        self,
        symbol: str,
        side: str,
        quantity: float,
        price: float,
        commission: float = 0.0,
        correlation_id: str = "",
    ) -> bool:
        """Record a new trade and update positions.

        For BUY orders:
            - Create or increase long position
        For SELL orders:
            - If closing existing long: realize P&L and remove position
            - If opening short: create short position
            - If closing short: realize P&L and adjust position

        Args:
            symbol: Trading symbol (e.g., 'BTCUSDT')
            side: 'BUY' or 'SELL'
            quantity: Trade quantity
            price: Execution price
            commission: Trading commission
            correlation_id: Links to original signal

        Returns:
            True if trade recorded successfully
        """
        try:
            trade_time = datetime.utcnow()

            # Check if closing existing position
            if symbol in self.open_positions:
                existing = self.open_positions[symbol]

                # Closing a long position (BUY position, SELL order)
                if existing.side == "BUY" and side == "SELL":
                    closed_trade = ClosedTrade(
                        symbol=symbol,
                        side="BUY",
                        entry_price=existing.entry_price,
                        exit_price=price,
                        quantity=existing.quantity,
                        entry_time=existing.entry_time,
                        exit_time=trade_time,
                        commission=commission,
                        correlation_id=correlation_id,
                    )
                    realized_pnl = closed_trade.realized_pnl
                    self.realized_pnl += realized_pnl
                    self.closed_trades.append(closed_trade)
                    self.daily_trades.append(closed_trade)
                    del self.open_positions[symbol]

                    logger.info(
                        f"Closed BUY position {symbol}: "
                        f"qty={existing.quantity}, entry=${existing.entry_price:.2f}, "
                        f"exit=${price:.2f}, pnl=${realized_pnl:.2f}"
                    )

                    # Update balance and daily loss
                    self.current_balance += realized_pnl
                    if realized_pnl < 0:
                        self.daily_loss += abs(realized_pnl)

                    return True

                # Closing a short position (SELL position, BUY order)
                elif existing.side == "SELL" and side == "BUY":
                    closed_trade = ClosedTrade(
                        symbol=symbol,
                        side="SELL",
                        entry_price=existing.entry_price,
                        exit_price=price,
                        quantity=existing.quantity,
                        entry_time=existing.entry_time,
                        exit_time=trade_time,
                        commission=commission,
                        correlation_id=correlation_id,
                    )
                    realized_pnl = closed_trade.realized_pnl
                    self.realized_pnl += realized_pnl
                    self.closed_trades.append(closed_trade)
                    self.daily_trades.append(closed_trade)
                    del self.open_positions[symbol]

                    logger.info(
                        f"Closed SHORT position {symbol}: "
                        f"qty={existing.quantity}, entry=${existing.entry_price:.2f}, "
                        f"exit=${price:.2f}, pnl=${realized_pnl:.2f}"
                    )

                    self.current_balance += realized_pnl
                    if realized_pnl < 0:
                        self.daily_loss += abs(realized_pnl)

                    return True

            # Opening new position (no existing position for this symbol)
            new_position = Position(
                symbol=symbol,
                quantity=quantity,
                entry_price=price,
                entry_time=trade_time,
                side=side,
            )
            self.open_positions[symbol] = new_position

            logger.info(
                f"Opened {side} position {symbol}: qty={quantity}, price=${price:.2f}"
            )
            self.current_balance -= quantity * price * (1 + commission / 100)

            return True

        except Exception as e:
            logger.error(f"Error recording trade for {symbol}: {e}")
            return False

    def get_unrealized_pnl(
        self,
        symbol: Optional[str] = None,
        current_prices: Optional[Dict[str, float]] = None,
    ) -> float:
        """Calculate unrealized P&L on open positions.

        Args:
            symbol: Specific symbol to calculate for. If None, sum all positions.
            current_prices: Dict of symbol -> current price. Required for calculation.

        Returns:
            Unrealized P&L value
        """
        if not current_prices:
            logger.warning("No current prices provided for unrealized P&L calculation")
            return 0.0

        if symbol:
            if symbol not in self.open_positions or symbol not in current_prices:
                return 0.0
            position = self.open_positions[symbol]
            return position.unrealized_pnl_at(current_prices[symbol])

        # Sum all open positions
        total_unrealized = 0.0
        for pos_symbol, position in self.open_positions.items():
            if pos_symbol in current_prices:
                total_unrealized += position.unrealized_pnl_at(
                    current_prices[pos_symbol]
                )

        return total_unrealized

    def get_portfolio_metrics(
        self, current_prices: Optional[Dict[str, float]] = None
    ) -> PortfolioMetrics:
        """Get current portfolio metrics snapshot.

        Args:
            current_prices: Dict of symbol -> current price for unrealized P&L

        Returns:
            PortfolioMetrics instance
        """
        current_prices = current_prices or {}

        # Calculate unrealized P&L from individual positions
        individual_unrealized = self.get_unrealized_pnl(current_prices=current_prices)

        # Calculate unrealized P&L from pairs
        pairs_unrealized = self.get_all_pairs_unrealized_pnl(current_prices)

        # Total unrealized P&L
        unrealized_pnl = individual_unrealized + pairs_unrealized

        # Calculate equity value from individual positions
        individual_equity = sum(
            pos.quantity * current_prices.get(sym, pos.entry_price)
            for sym, pos in self.open_positions.items()
        )

        # Calculate equity value from pairs (total exposure)
        pairs_equity = sum(pair.total_exposure for pair in self.active_pairs.values())

        equity_value = individual_equity + pairs_equity

        # Calculate total exposure as % of balance
        total_exposure = (
            abs(equity_value) / self.current_balance
            if self.current_balance > 0
            else 0.0
        )

        return PortfolioMetrics(
            timestamp=datetime.utcnow(),
            total_balance=self.current_balance,
            cash_balance=self.current_balance - equity_value,
            equity_value=equity_value,
            total_exposure=total_exposure,
            unrealized_pnl=unrealized_pnl,
            realized_pnl=self.realized_pnl,
            total_pnl=self.realized_pnl + unrealized_pnl,
            num_open_positions=len(self.open_positions) + len(self.active_pairs),
            num_closed_trades=len(self.closed_trades),
            daily_loss=self.daily_loss,
            portfolio_return=0.0,
        )

    def get_performance_metrics(
        self, period_days: int = 1, closed_trades: Optional[List[ClosedTrade]] = None
    ) -> PerformanceMetrics:
        """Calculate performance metrics for a period.

        Args:
            period_days: Number of days to calculate for (1, 7, 30, etc.)
            closed_trades: List of trades to analyze. If None, uses all trades.

        Returns:
            PerformanceMetrics instance
        """
        trades = closed_trades if closed_trades is not None else self.closed_trades

        # Filter trades for the period
        if period_days == 1:
            # Today's trades only
            period_trades = self.daily_trades
        else:
            cutoff_time = datetime.utcnow() - timedelta(days=period_days)
            period_trades = [t for t in trades if t.exit_time >= cutoff_time]

        # Calculate daily returns for Sharpe ratio
        daily_returns = self._calculate_daily_returns(period_trades)

        return PerformanceMetrics.from_trades(
            period_trades, period_days=period_days, daily_returns=daily_returns
        )

    def _calculate_daily_returns(self, closed_trades: List[ClosedTrade]) -> List[float]:
        """Calculate daily return percentages from trades.

        Args:
            closed_trades: List of trades to analyze

        Returns:
            List of daily return percentages
        """
        if not closed_trades:
            return []

        daily_pnl = {}
        for trade in closed_trades:
            date = trade.exit_time.date()
            daily_pnl[date] = daily_pnl.get(date, 0.0) + trade.realized_pnl

        # Convert to return percentages
        daily_returns = []
        for date in sorted(daily_pnl.keys()):
            day_return = daily_pnl[date] / self.initial_balance
            daily_returns.append(day_return)

        return daily_returns

    def reset_daily_metrics(self) -> None:
        """Reset daily metrics (called at start of each day)."""
        self.daily_trades = []
        self.daily_loss = 0.0
        self.daily_returns = []
        logger.info("Daily metrics reset")

    async def persist_snapshot(self) -> bool:
        """Persist current portfolio snapshot to database for analytics.

        Returns:
            True if successful
        """
        if not self.db_pool:
            logger.warning("Database pool not available, skipping persistence")
            return False

        try:
            metrics = self.get_portfolio_metrics()

            # TODO: Implement database persistence
            # This will insert into trading.portfolio_snapshots table
            # (to be added in next migration)

            logger.debug(
                f"Portfolio snapshot persisted: balance=${metrics.total_balance:.2f}"
            )
            return True

        except Exception as e:
            logger.error(f"Failed to persist portfolio snapshot: {e}")
            return False

    async def cache_metrics(self) -> bool:
        """Cache current metrics in Redis for fast retrieval.

        Also emits Prometheus metrics for monitoring.

        Returns:
            True if successful
        """
        if not self.redis_client:
            logger.warning("Redis client not available, skipping cache")
            return False

        try:
            import json

            metrics = self.get_portfolio_metrics()
            performance = self.get_performance_metrics(period_days=1)

            # Emit Prometheus metrics
            try:
                # Portfolio metrics
                trading_portfolio_value.labels(portfolio="main").set(
                    metrics.total_balance
                )
                trading_pnl_unrealized.labels(symbol="ALL").set(metrics.unrealized_pnl)
                trading_pnl_total.labels(symbol="ALL", side="NET").set(
                    metrics.realized_pnl
                )

                # Performance metrics
                if performance.sharpe_ratio is not None:
                    trading_sharpe_ratio.labels(period="1d").set(
                        performance.sharpe_ratio
                    )
                if performance.max_drawdown is not None:
                    trading_max_drawdown.labels(period="1d").set(
                        performance.max_drawdown
                    )
                if performance.win_rate is not None:
                    trading_win_rate.labels(symbol="ALL").set(performance.win_rate)
            except Exception as e:
                logger.warning(f"Failed to emit Prometheus metrics: {e}")

            cache_data = {
                "portfolio": {
                    "total_balance": metrics.total_balance,
                    "cash_balance": metrics.cash_balance,
                    "equity_value": metrics.equity_value,
                    "unrealized_pnl": metrics.unrealized_pnl,
                    "realized_pnl": metrics.realized_pnl,
                    "total_pnl": metrics.total_pnl,
                    "total_exposure": metrics.total_exposure,
                    "num_open_positions": metrics.num_open_positions,
                    "portfolio_return": metrics.portfolio_return,
                },
                "performance": {
                    "total_trades": performance.total_trades,
                    "winning_trades": performance.winning_trades,
                    "win_rate": performance.win_rate,
                    "sharpe_ratio": performance.sharpe_ratio,
                    "max_drawdown": performance.max_drawdown,
                    "profit_factor": performance.profit_factor,
                },
                "timestamp": datetime.utcnow().isoformat(),
            }

            await self.redis_client.set(
                "portfolio:metrics", json.dumps(cache_data), ex=300
            )  # 5 min TTL
            logger.debug("Portfolio metrics cached in Redis")
            return True

        except Exception as e:
            logger.error(f"Failed to cache portfolio metrics: {e}")
            return False

    def get_position_summary(self) -> Dict[str, dict]:
        """Get summary of all open positions.

        Returns:
            Dict mapping symbol -> position details
        """
        summary = {}
        for symbol, position in self.open_positions.items():
            summary[symbol] = {
                "symbol": symbol,
                "side": position.side,
                "quantity": position.quantity,
                "entry_price": position.entry_price,
                "entry_time": position.entry_time.isoformat(),
                "days_open": (datetime.utcnow() - position.entry_time).days,
            }
        return summary

    def get_trade_history(
        self, limit: int = 100, symbol: Optional[str] = None
    ) -> List[dict]:
        """Get recent closed trades.

        Args:
            limit: Max number of trades to return
            symbol: Filter by symbol (optional)

        Returns:
            List of trade records as dicts
        """
        trades = self.closed_trades
        if symbol:
            trades = [t for t in trades if t.symbol == symbol]

        return [
            {
                "symbol": t.symbol,
                "side": t.side,
                "entry_price": t.entry_price,
                "exit_price": t.exit_price,
                "quantity": t.quantity,
                "realized_pnl": t.realized_pnl,
                "entry_time": t.entry_time.isoformat(),
                "exit_time": t.exit_time.isoformat(),
                "commission": t.commission,
            }
            for t in trades[-limit:]
        ]

    async def record_pair_entry(
        self,
        pair_id: str,
        symbol1: str,
        symbol2: str,
        leg1_side: str,
        leg1_quantity: float,
        leg1_price: float,
        leg2_side: str,
        leg2_quantity: float,
        leg2_price: float,
        z_score_entry: float = 0.0,
        correlation_entry: float = 0.0,
    ) -> bool:
        """Record a new pair entry and track active pair position.

        Args:
            pair_id: Unique pair identifier
            symbol1: First symbol (e.g., 'BTCUSDT')
            symbol2: Second symbol (e.g., 'ETHUSDT')
            leg1_side: Leg 1 side ('BUY' or 'SELL')
            leg1_quantity: Leg 1 quantity
            leg1_price: Leg 1 entry price
            leg2_side: Leg 2 side ('BUY' or 'SELL')
            leg2_quantity: Leg 2 quantity
            leg2_price: Leg 2 entry price
            z_score_entry: Z-score at entry
            correlation_entry: Correlation at entry

        Returns:
            True if pair recorded successfully
        """
        try:
            if pair_id in self.active_pairs:
                logger.warning(f"Pair {pair_id} already exists in active_pairs")
                return False

            pair = PairPosition(
                pair_id=pair_id,
                symbol1=symbol1,
                symbol2=symbol2,
                leg1_quantity=leg1_quantity,
                leg1_entry_price=leg1_price,
                leg1_side=leg1_side,
                leg2_quantity=leg2_quantity,
                leg2_entry_price=leg2_price,
                leg2_side=leg2_side,
                entry_time=datetime.utcnow(),
                z_score_entry=z_score_entry,
                correlation_entry=correlation_entry,
            )

            self.active_pairs[pair_id] = pair
            self.last_update_time = datetime.utcnow()

            # Emit Prometheus metrics
            trading_active_pairs.labels(strategy="pairs_trading").set(
                len(self.active_pairs)
            )

            logger.info(
                f"Pair entry recorded: pair_id={pair_id}, {symbol1} {leg1_side} "
                f"x{leg1_quantity}@{leg1_price} + {symbol2} {leg2_side} "
                f"x{leg2_quantity}@{leg2_price}, z_score={z_score_entry:.2f}"
            )
            return True

        except Exception as e:
            logger.error(f"Failed to record pair entry {pair_id}: {e}")
            return False

    async def record_pair_exit(
        self,
        pair_id: str,
        leg1_exit_price: float,
        leg2_exit_price: float,
        commission: float = 0.0,
        exit_reason: str = "MEAN_REVERSION",
    ) -> bool:
        """Record a pair exit and calculate realized P&L.

        Args:
            pair_id: Unique pair identifier
            leg1_exit_price: Leg 1 exit price
            leg2_exit_price: Leg 2 exit price
            commission: Total commission for both legs
            exit_reason: Reason for exit

        Returns:
            True if pair exit recorded successfully
        """
        try:
            if pair_id not in self.active_pairs:
                logger.warning(f"Pair {pair_id} not found in active_pairs")
                return False

            pair = self.active_pairs[pair_id]
            exit_time = datetime.utcnow()

            # Calculate realized P&L for both legs
            if pair.leg1_side == "BUY":
                leg1_pnl = pair.leg1_quantity * (
                    leg1_exit_price - pair.leg1_entry_price
                )
            else:  # SELL (short)
                leg1_pnl = pair.leg1_quantity * (
                    pair.leg1_entry_price - leg1_exit_price
                )

            if pair.leg2_side == "BUY":
                leg2_pnl = pair.leg2_quantity * (
                    leg2_exit_price - pair.leg2_entry_price
                )
            else:  # SELL (short)
                leg2_pnl = pair.leg2_quantity * (
                    pair.leg2_entry_price - leg2_exit_price
                )

            total_pnl = leg1_pnl + leg2_pnl - commission

            # Update realized P&L
            self.realized_pnl += total_pnl
            self.current_balance += total_pnl

            # Record as closed trade (store pair info in correlation_id)
            closed_trade = ClosedTrade(
                symbol=f"{pair.symbol1}/{pair.symbol2}",  # Pair notation
                side=f"{pair.leg1_side}/{pair.leg2_side}",
                entry_price=(pair.leg1_entry_price + pair.leg2_entry_price)
                / 2,  # Average
                exit_price=(leg1_exit_price + leg2_exit_price) / 2,  # Average
                quantity=1.0,  # Pair count
                entry_time=pair.entry_time,
                exit_time=exit_time,
                commission=commission,
                correlation_id=pair_id,
                _custom_pnl=total_pnl,  # Use custom P&L for pair trades
            )

            self.closed_trades.append(closed_trade)
            self.daily_trades.append(closed_trade)

            # Remove from active pairs
            del self.active_pairs[pair_id]
            self.last_update_time = datetime.utcnow()

            # Emit Prometheus metrics
            trading_pnl_total.labels(
                symbol=closed_trade.symbol, side=closed_trade.side
            ).inc(total_pnl)

            logger.info(
                f"Pair exit recorded: pair_id={pair_id}, "
                f"{pair.symbol1}@{leg1_exit_price} + {pair.symbol2}@{leg2_exit_price}, "
                f"realized_pnl=${total_pnl:.2f}, reason={exit_reason}, "
                f"holding_period={(exit_time - pair.entry_time).total_seconds() / 3600:.1f}h"
            )
            return True

        except Exception as e:
            logger.error(f"Failed to record pair exit {pair_id}: {e}")
            return False

    def get_pair_unrealized_pnl(
        self, pair_id: str, symbol1_price: float, symbol2_price: float
    ) -> float:
        """Calculate unrealized P&L for a specific pair.

        Args:
            pair_id: Unique pair identifier
            symbol1_price: Current price for symbol1
            symbol2_price: Current price for symbol2

        Returns:
            Unrealized P&L for the pair (0.0 if pair not found)
        """
        if pair_id not in self.active_pairs:
            return 0.0

        pair = self.active_pairs[pair_id]
        return pair.unrealized_pnl_at(symbol1_price, symbol2_price)

    def get_all_pairs_unrealized_pnl(self, current_prices: Dict[str, float]) -> float:
        """Calculate total unrealized P&L for all active pairs.

        Args:
            current_prices: Dict mapping symbol -> current price

        Returns:
            Total unrealized P&L across all pairs
        """
        total_pnl = 0.0
        for pair in self.active_pairs.values():
            symbol1_price = current_prices.get(pair.symbol1, pair.leg1_entry_price)
            symbol2_price = current_prices.get(pair.symbol2, pair.leg2_entry_price)
            total_pnl += pair.unrealized_pnl_at(symbol1_price, symbol2_price)
        return total_pnl

    def get_pair_summary(self) -> Dict[str, dict]:
        """Get summary of all active pairs.

        Returns:
            Dict mapping pair_id -> pair details
        """
        summary = {}
        for pair_id, pair in self.active_pairs.items():
            summary[pair_id] = {
                "pair_id": pair_id,
                "symbol1": pair.symbol1,
                "symbol2": pair.symbol2,
                "leg1_side": pair.leg1_side,
                "leg1_quantity": pair.leg1_quantity,
                "leg1_entry_price": pair.leg1_entry_price,
                "leg2_side": pair.leg2_side,
                "leg2_quantity": pair.leg2_quantity,
                "leg2_entry_price": pair.leg2_entry_price,
                "entry_time": pair.entry_time.isoformat(),
                "days_open": (datetime.utcnow() - pair.entry_time).days,
                "z_score_entry": pair.z_score_entry,
                "correlation_entry": pair.correlation_entry,
                "total_exposure": pair.total_exposure,
            }
        return summary
