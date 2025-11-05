"""Backtesting engine for historical strategy validation.

Responsibilities:
- Load historical market data from TimescaleDB
- Replay market data tick-by-tick in chronological order
- Execute strategy signals and simulate order fills
- Track positions, trades, and portfolio metrics
- Integrate with PairsStrategy for signal generation

Design:
- Event-driven: Feed ticks to strategy, handle signal generation
- Configuration over code: All backtest parameters configurable
- Realistic simulation: Model transaction costs, slippage, fees
- Async/await: Non-blocking database and calculation operations

Per docs/design.md §3.3 (Testing Strategy, System Tests)
and T-009 Acceptance Criteria.
"""

import copy
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple


from src.data.db import get_db_pool
from src.strategies.base_strategy import SignalType, StrategySignal
from src.strategies.pairs_trading import PairsStrategy
from src.utils.logging import logger


@dataclass
class BacktestConfig:
    """Configuration for backtest execution."""

    pair: Tuple[str, str]  # e.g., ("BTCUSDT", "ETHUSDT")
    start_date: datetime
    end_date: datetime
    initial_balance: float = 10000.0  # Starting capital in USDT
    position_size_pct: float = 0.5  # % of balance per leg
    fees_pct: float = 0.001  # Binance 0.1% maker fee
    slippage_pct: float = 0.0005  # Additional slippage (0.05%)
    strategy_params: Dict = field(default_factory=dict)  # zscore_entry, etc.

    def validate(self) -> None:
        """Validate configuration parameters.

        Raises:
            ValueError: If configuration is invalid
        """
        if not self.pair or len(self.pair) != 2:
            raise ValueError("pair must be a tuple of 2 symbols")
        if self.initial_balance <= 0:
            raise ValueError("initial_balance must be positive")
        if not (0 < self.position_size_pct <= 1.0):
            raise ValueError("position_size_pct must be between 0 and 1")
        if not (0 <= self.fees_pct <= 0.01):
            raise ValueError("fees_pct must be between 0% and 1%")
        if not (0 <= self.slippage_pct <= 0.01):
            raise ValueError("slippage_pct must be between 0% and 1%")
        if self.start_date >= self.end_date:
            raise ValueError("start_date must be before end_date")
        if not self.strategy_params:
            raise ValueError("strategy_params must not be empty")


@dataclass
class Tick:
    """Single market data tick (price + volume)."""

    symbol: str
    timestamp: datetime
    close: float  # Last trade price
    open: float
    high: float
    low: float
    volume: float
    bid: float = 0.0
    ask: float = 0.0

    @classmethod
    def from_db_row(cls, row: dict) -> "Tick":
        """Create Tick from database row.

        Args:
            row: Dict with keys: symbol, timestamp, open, high, low, close, volume, bid, ask

        Returns:
            Tick instance
        """
        return cls(
            symbol=row["symbol"],
            timestamp=row["timestamp"],
            close=float(row["close"]),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            volume=float(row["volume"]),
            bid=float(row.get("bid", 0.0)),
            ask=float(row.get("ask", 0.0)),
        )


@dataclass
class SimulatedTrade:
    """Record of a simulated trade during backtest."""

    trade_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime = field(default_factory=datetime.utcnow)
    symbol: str = ""
    side: str = ""  # "BUY" or "SELL"
    entry_price: float = 0.0
    entry_quantity: float = 0.0
    exit_price: Optional[float] = None
    exit_time: Optional[datetime] = None
    commission: float = 0.0
    slippage: float = 0.0
    realized_pnl: Optional[float] = None
    status: str = "OPEN"  # "OPEN", "CLOSED"


@dataclass
class BacktestSnapshot:
    """Portfolio state at a point in time during backtest."""

    timestamp: datetime
    cash_balance: float
    equity_value: float  # Market value of open positions
    total_portfolio_value: float
    open_trades: Dict[str, SimulatedTrade] = field(default_factory=dict)
    unrealized_pnl: float = 0.0
    realized_pnl: float = 0.0
    num_trades: int = 0


class BacktestEngine:
    """Main backtesting engine for strategy validation."""

    def __init__(self, config: BacktestConfig):
        """Initialize backtest engine.

        Args:
            config: BacktestConfig with execution parameters

        Raises:
            ValueError: If configuration is invalid
        """
        config.validate()
        self.config = config
        self.strategy: Optional[PairsStrategy] = None
        self.trades: List[SimulatedTrade] = []
        self.snapshots: List[BacktestSnapshot] = []
        self.current_snapshot: Optional[BacktestSnapshot] = None
        self.current_prices: Dict[str, float] = {}  # Latest price per symbol
        self._market_data_cache: Optional[List[Tick]] = None
        self._last_snapshot_time: Optional[datetime] = None

    async def run(self) -> "BacktestReport":
        """Execute backtest end-to-end.

        Returns:
            BacktestReport with all metrics and trades

        Raises:
            Exception: If database operations fail
        """
        logger.info(
            f"Starting backtest: {self.config.pair} "
            f"from {self.config.start_date} to {self.config.end_date}"
        )

        start_time = datetime.utcnow()

        try:
            # 1. Load market data
            market_data = await self._load_market_data()
            if not market_data:
                raise ValueError("No market data found for backtest period")

            logger.info(f"Loaded {len(market_data)} ticks from database")

            # 2. Initialize strategy
            self.strategy = PairsStrategy(self.config.strategy_params)
            logger.info(
                "Strategy initialized with params: {self.config.strategy_params}"
            )

            # 3. Initialize portfolio
            initial_tick = market_data[0]
            self.current_snapshot = BacktestSnapshot(
                timestamp=initial_tick.timestamp,
                cash_balance=self.config.initial_balance,
                equity_value=0.0,
                total_portfolio_value=self.config.initial_balance,
                open_trades={},
                unrealized_pnl=0.0,
                realized_pnl=0.0,
            )
            self.current_prices = {
                self.config.pair[0]: initial_tick.close,
                self.config.pair[1]: initial_tick.close,
            }

            # 4. Replay ticks
            logger.info("Starting tick replay...")
            for i, tick in enumerate(market_data):
                await self._process_tick(tick)
                if (i + 1) % 10000 == 0:
                    logger.debug(f"Processed {i + 1}/{len(market_data)} ticks")

            # 5. Close remaining open positions at final prices
            for trade_id, trade in list(self.current_snapshot.open_trades.items()):
                final_price = self.current_prices.get(trade.symbol, trade.entry_price)
                await self._close_trade(trade, final_price)

            # 6. Take final snapshot
            self.snapshots.append(copy.deepcopy(self.current_snapshot))

            logger.info(f"Backtest complete: {len(self.trades)} trades executed")

            # 7. Calculate report
            execution_time = (datetime.utcnow() - start_time).total_seconds()
            report = BacktestReport(
                config=self.config,
                trades=self.trades,
                snapshots=self.snapshots,
                initial_balance=self.config.initial_balance,
                execution_duration_seconds=execution_time,
            )

            return report

        except Exception as e:
            logger.error(f"Backtest failed: {e}", exc_info=True)
            raise

    async def _load_market_data(self) -> List[Tick]:
        """Load historical market data from TimescaleDB.

        Queries market_data table for both symbols in date range,
        merges into chronological tick stream.

        Returns:
            List of Tick objects sorted by timestamp (ASC)

        Raises:
            Exception: If database operation fails
        """
        if self._market_data_cache is not None:
            return self._market_data_cache

        pool = await get_db_pool()

        # Query for both symbols
        query = """
            SELECT timestamp, symbol, open, high, low, close, volume, 
                   COALESCE(bid, 0.0) as bid, COALESCE(ask, 0.0) as ask
            FROM trading.market_data
            WHERE symbol = ANY($1)
              AND timestamp >= $2
              AND timestamp <= $3
            ORDER BY timestamp ASC
        """

        symbols = list(self.config.pair)
        rows = await pool.fetch(
            query, symbols, self.config.start_date, self.config.end_date
        )

        if not rows:
            logger.warning(
                f"No market data found for {symbols} "
                f"between {self.config.start_date} and {self.config.end_date}"
            )
            return []

        # Convert to Tick objects
        ticks = [Tick.from_db_row(dict(row)) for row in rows]

        # Cache for reuse
        self._market_data_cache = ticks

        logger.info(f"Loaded {len(ticks)} ticks from database")
        return ticks

    async def _process_tick(self, tick: Tick) -> None:
        """Process a single market data tick.

        1. Update current price
        2. Feed tick to strategy
        3. Check if strategy generated signal
        4. If signal: simulate order execution
        5. Update portfolio snapshot
        6. Take periodic snapshots

        Args:
            tick: Market data tick to process
        """
        # Update current price
        self.current_prices[tick.symbol] = tick.close

        # Feed to strategy
        signal = await self.strategy.on_tick(tick)

        # Execute signal if generated
        if signal and signal.signal_type != SignalType.HOLD:
            await self._execute_signal(signal, tick)

        # Update portfolio value based on current prices
        await self._update_portfolio_value(tick)

        # Take snapshot at intervals (hourly or every 10k ticks)
        if self._should_snapshot(tick):
            self.snapshots.append(copy.deepcopy(self.current_snapshot))
            self._last_snapshot_time = tick.timestamp

    async def _execute_signal(self, signal: StrategySignal, tick: Tick) -> None:
        """Simulate order execution on a strategy signal.

        For BUY signal (entry):
            - Long leg: BUY symbol1 at tick price + slippage
            - Short leg: SELL symbol2 at tick price - slippage
            - Close cash for both positions

        For SELL signal (exit):
            - Close long positions
            - Close short positions
            - Return cash to balance

        Args:
            signal: StrategySignal from strategy
            tick: Tick that triggered signal
        """
        try:
            if signal.signal_type == SignalType.BUY:
                # Entry: create new position pair
                qty = self._calculate_position_size(
                    self.current_snapshot.cash_balance, tick.close
                )

                if qty <= 0:
                    logger.warning(
                        f"Cannot enter position: insufficient balance "
                        f"(balance={self.current_snapshot.cash_balance}, price={tick.close})"
                    )
                    return

                # Create two trades (long + short)
                long_trade = SimulatedTrade(
                    timestamp=tick.timestamp,
                    symbol=self.config.pair[0],
                    side="BUY",
                    entry_price=tick.close * (1 + self.config.slippage_pct),
                    entry_quantity=qty,
                )

                short_trade = SimulatedTrade(
                    timestamp=tick.timestamp,
                    symbol=self.config.pair[1],
                    side="SELL",
                    entry_price=tick.close * (1 - self.config.slippage_pct),
                    entry_quantity=qty,
                )

                # Deduct cash (both legs cost qty * price)
                cash_used = qty * tick.close * 2
                self.current_snapshot.cash_balance -= cash_used
                self.current_snapshot.open_trades[long_trade.trade_id] = long_trade
                self.current_snapshot.open_trades[short_trade.trade_id] = short_trade

                logger.debug(
                    f"ENTRY: BUY {qty} {self.config.pair[0]} "
                    f"+ SELL {qty} {self.config.pair[1]} "
                    f"@ {tick.close} (cash_remaining={self.current_snapshot.cash_balance})"
                )

            elif signal.signal_type == SignalType.SELL:
                # Exit: close existing positions
                for trade_id, trade in list(self.current_snapshot.open_trades.items()):
                    if trade.status == "OPEN":
                        exit_price = tick.close * (
                            1 - self.config.slippage_pct
                            if trade.side == "BUY"
                            else 1 + self.config.slippage_pct
                        )
                        await self._close_trade(trade, exit_price)

                logger.debug(f"EXIT: Closed all positions @ {tick.close}")

        except Exception as e:
            logger.error(f"Error executing signal: {e}", exc_info=True)

    async def _close_trade(self, trade: SimulatedTrade, exit_price: float) -> None:
        """Close an open trade and calculate realized P&L.

        Args:
            trade: SimulatedTrade to close
            exit_price: Exit price
        """
        if trade.status != "OPEN":
            return

        # Calculate commission and slippage
        commission = trade.entry_quantity * exit_price * self.config.fees_pct
        slippage = abs(trade.entry_price - exit_price) * trade.entry_quantity

        # Calculate P&L
        if trade.side == "BUY":
            pnl = trade.entry_quantity * (exit_price - trade.entry_price) - commission
        else:  # SELL
            pnl = trade.entry_quantity * (trade.entry_price - exit_price) - commission

        # Update trade
        trade.exit_price = exit_price
        trade.commission = commission
        trade.slippage = slippage
        trade.realized_pnl = pnl
        trade.status = "CLOSED"
        trade.exit_time = self.current_snapshot.timestamp

        # Return cash to balance
        self.current_snapshot.cash_balance += (
            trade.entry_quantity * exit_price - commission
        )

        # Update portfolio metrics
        self.current_snapshot.realized_pnl += pnl
        self.current_snapshot.num_trades += 1

        # Remove from open trades
        del self.current_snapshot.open_trades[trade.trade_id]

        # Record trade
        self.trades.append(trade)

    async def _update_portfolio_value(self, tick: Tick) -> None:
        """Recalculate portfolio equity value based on current tick.

        Args:
            tick: Current market data tick
        """
        equity = 0.0

        for trade in self.current_snapshot.open_trades.values():
            if trade.symbol == tick.symbol:
                if trade.side == "BUY":
                    equity += trade.entry_quantity * (tick.close - trade.entry_price)
                else:  # SELL
                    equity += trade.entry_quantity * (trade.entry_price - tick.close)

        self.current_snapshot.equity_value = equity
        self.current_snapshot.unrealized_pnl = equity
        self.current_snapshot.total_portfolio_value = (
            self.current_snapshot.cash_balance + equity
        )

    def _calculate_position_size(self, balance: float, price: float) -> float:
        """Calculate position size based on balance and current price.

        Returns:
            Position size (quantity to trade)
        """
        # Allocate position_size_pct of balance to each leg
        # Two legs needed (long + short), so each leg gets half the allocation
        position_value = balance * self.config.position_size_pct / 2.0
        qty = position_value / price

        return max(0.0, qty)

    def _should_snapshot(self, tick: Tick) -> bool:
        """Determine if portfolio snapshot should be taken.

        Takes snapshot every hour or on position entry/exit.

        Args:
            tick: Current tick

        Returns:
            True if snapshot should be taken
        """
        if self._last_snapshot_time is None:
            return True

        time_since_last = tick.timestamp - self._last_snapshot_time
        if time_since_last >= timedelta(hours=1):
            return True

        return False


@dataclass
class BacktestReport:
    """Complete backtest execution report."""

    config: BacktestConfig
    trades: List[SimulatedTrade]
    snapshots: List[BacktestSnapshot]
    initial_balance: float
    execution_duration_seconds: float

    @property
    def final_balance(self) -> float:
        """Get final portfolio balance."""
        return (
            self.snapshots[-1].total_portfolio_value
            if self.snapshots
            else self.initial_balance
        )

    @property
    def total_return(self) -> float:
        """Calculate total return percentage."""
        if not self.snapshots or self.initial_balance == 0:
            return 0.0
        return (self.final_balance - self.initial_balance) / self.initial_balance

    @property
    def total_trades(self) -> int:
        """Get total number of executed trades."""
        return len(self.trades)

    @property
    def winning_trades(self) -> int:
        """Get number of winning trades."""
        return len([t for t in self.trades if t.realized_pnl and t.realized_pnl > 0])

    @property
    def losing_trades(self) -> int:
        """Get number of losing trades."""
        return len([t for t in self.trades if t.realized_pnl and t.realized_pnl < 0])

    @property
    def win_rate(self) -> float:
        """Calculate win rate (% of profitable trades)."""
        if not self.trades:
            return 0.0
        return self.winning_trades / len(self.trades)

    @property
    def total_commission(self) -> float:
        """Calculate total commission paid."""
        return sum(t.commission for t in self.trades)

    @property
    def gross_profit(self) -> float:
        """Calculate sum of all winning trades."""
        return sum(
            t.realized_pnl for t in self.trades if t.realized_pnl and t.realized_pnl > 0
        )

    @property
    def gross_loss(self) -> float:
        """Calculate sum of all losing trades."""
        return sum(
            t.realized_pnl for t in self.trades if t.realized_pnl and t.realized_pnl < 0
        )

    @property
    def profit_factor(self) -> float:
        """Calculate profit factor (gross_profit / abs(gross_loss))."""
        if self.gross_loss == 0:
            return float("inf") if self.gross_profit > 0 else 1.0
        return self.gross_profit / abs(self.gross_loss)

    @property
    def avg_trade_pnl(self) -> float:
        """Calculate average P&L per trade."""
        if not self.trades:
            return 0.0
        return sum(t.realized_pnl for t in self.trades) / len(self.trades)

    def get_equity_curve(self) -> List[Tuple[datetime, float]]:
        """Get equity curve for graphing.

        Returns:
            List of (timestamp, portfolio_value) tuples
        """
        return [(s.timestamp, s.total_portfolio_value) for s in self.snapshots]

    def summary(self) -> str:
        """Get human-readable summary of backtest results.

        Returns:
            Formatted summary string
        """
        return f"""
Backtest Report: {self.config.pair[0]} vs {self.config.pair[1]}
{'-' * 60}
Period:                 {self.config.start_date} to {self.config.end_date}
Initial Balance:        ${self.initial_balance:,.2f}
Final Balance:          ${self.final_balance:,.2f}
Total Return:           {self.total_return * 100:.2f}%

Trades:
  Total Trades:         {self.total_trades}
  Winning Trades:       {self.winning_trades}
  Losing Trades:        {self.losing_trades}
  Win Rate:             {self.win_rate * 100:.2f}%
  Profit Factor:        {self.profit_factor:.2f}
  Avg Trade P&L:        ${self.avg_trade_pnl:,.2f}

Profitability:
  Gross Profit:         ${self.gross_profit:,.2f}
  Gross Loss:           ${self.gross_loss:,.2f}
  Total Commission:     ${self.total_commission:,.2f}

Execution:
  Duration:             {self.execution_duration_seconds:.2f}s
{'-' * 60}
        """.strip()
