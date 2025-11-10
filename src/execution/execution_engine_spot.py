"""Order execution engine for spot margin trading.

Implements order placement, cancellation, and margin management for pairs trading.
Ensures idempotent operations using client order IDs and integrates risk validation.

Design per docs/design_t007_execution_engine.md:
- Idempotent order operations with GUID client order IDs
- Margin account operations (borrow/repay for short positions)
- Order status polling with configurable timeout
- Trade history logging to TimescaleDB with correlation IDs
- RiskManager integration as validation gate
"""

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from src.data.operations import ActivePairsCRUD
from src.execution.binance_client import BinanceClient
from src.monitoring.metrics import (
    execution_order_latency_seconds,
    execution_orders_failed,
    execution_orders_filled,
    execution_orders_placed,
    execution_pair_reversals_total,
    execution_pairs_closed,
    execution_pairs_failed,
    execution_pairs_opened,
)
from src.risk.risk_manager import RiskManager
from src.strategies.base_strategy import PairLeg, SignalType, StrategySignal
from src.utils.logging import logger


class OrderStatus(Enum):
    """Order status states."""

    PENDING = "PENDING"  # Order submitted, waiting for fill
    FILLED = "FILLED"  # Order completely filled
    PARTIALLY_FILLED = "PARTIALLY_FILLED"  # Order partially filled
    CANCELLED = "CANCELLED"  # Order cancelled
    FAILED = "FAILED"  # Order failed to place
    EXPIRED = "EXPIRED"  # Order expired


class BorrowStatus(Enum):
    """Margin borrow status."""

    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
    REPAID = "REPAID"


@dataclass
class ExecutionConfig:
    """Configuration for order execution engine."""

    order_timeout_seconds: int = field(
        default=50, metadata={"description": "Max time to wait for order fill"}
    )
    poll_interval_ms: int = field(
        default=100, metadata={"description": "Order status poll interval in ms"}
    )
    max_order_retries: int = field(default=3, metadata={"description": "Max retries"})
    use_market_orders: bool = field(
        default=False,
        metadata={"description": "Use market orders (faster, less control)"},
    )
    default_order_type: str = field(
        default="limit", metadata={"description": "Default order type"}
    )
    margin_enabled: bool = field(
        default=True, metadata={"description": "Enable margin trading"}
    )
    auto_borrow: bool = field(
        default=True, metadata={"description": "Auto-borrow for short positions"}
    )
    auto_repay: bool = field(
        default=True, metadata={"description": "Auto-repay when closing position"}
    )
    latency_target_ms: float = field(
        default=500, metadata={"description": "Target execution latency"}
    )
    max_orders_per_second: float = field(
        default=1, metadata={"description": "Rate limiting for order placement"}
    )
    position_size_usd: float = field(
        default=1000.0, metadata={"description": "Default position size in USD"}
    )


@dataclass
class Order:
    """Represents a trading order."""

    symbol: str
    side: str  # 'BUY' or 'SELL'
    amount: float  # Quantity to trade
    # quote_amount: float  # Quote amount for the trade
    order_type: str  # 'limit' or 'market'
    price: Optional[float] = None  # Required for limit orders
    client_order_id: str = field(
        default_factory=lambda: str(uuid.uuid4()),
        metadata={"description": "GUID for idempotency"},
    )
    correlation_id: str = ""  # Links to signal
    strategy: str = "pairs_trading"
    timestamp: datetime = field(default_factory=datetime.utcnow)


@dataclass
class ExecutionResult:
    """Result of order execution."""

    success: bool
    order_id: Optional[str] = None
    client_order_id: str = ""
    status: str = OrderStatus.FAILED.value
    filled_amount: float = 0.0
    average_price: float = 0.0
    latency_ms: float = 0.0
    error: Optional[str] = None
    correlation_id: str = ""


@dataclass
class Trade:
    """Trade record for database persistence."""

    symbol: str
    side: str
    quantity: float
    price: float
    commission: float
    order_id: str
    client_order_id: str
    correlation_id: str
    strategy: str = "pairs_trading"
    timestamp: datetime = field(default_factory=datetime.utcnow)
    session_id: str = ""


@dataclass
class BorrowRecord:
    """Margin borrow operation record."""

    asset: str
    amount: float
    borrow_id: Optional[str] = None
    status: BorrowStatus = BorrowStatus.PENDING
    interest_rate: float = 0.0
    borrow_time: datetime = field(default_factory=datetime.utcnow)
    repay_time: Optional[datetime] = None


@dataclass
class MarginAccount:
    """Margin account information."""

    total_asset_of_btc: float = 0.0
    total_liability_of_btc: float = 0.0
    total_net_asset_of_btc: float = 0.0
    user_asset: Dict[str, Dict[str, float]] = field(
        default_factory=dict
    )  # {asset: {free, locked, borrowed}}


class MarginManager:
    """Manages margin account operations (borrow, repay, limits)."""

    def __init__(self, binance_client: BinanceFuturesClient):
        """Initialize margin manager.

        Args:
            binance_client: BinanceClient instance for API calls
        """
        self.binance_client = binance_client
        self.active_borrows: Dict[str, BorrowRecord] = {}
        logger.info("MarginManager initialized")

    async def initialize_account(self) -> bool:
        """Verify margin account is enabled and accessible.

        Returns:
            True if margin account ready, False otherwise
        """
        try:
            # In production, would call CCXT to verify margin account
            # For now, assume enabled if no error
            logger.info("Margin account initialized")
            return True
        except Exception as e:
            logger.error(f"Failed to initialize margin account: {e}")
            return False

    async def get_max_borrowable(self, asset: str) -> float:
        """Get maximum borrowable amount for an asset.

        Args:
            asset: Asset to check (e.g., 'ETH')

        Returns:
            Maximum borrowable amount, 0 if error
        """
        try:
            # In production: call Binance sapi/v1/margin/maxBorrowable
            # For now, mock implementation
            logger.debug(f"Getting max borrowable for {asset}")
            return 1000.0  # Mock: 1000 ETH available
        except Exception as e:
            logger.error(f"Error getting max borrowable for {asset}: {e}")
            return 0.0

    async def borrow(self, asset: str, amount: float) -> Optional[str]:
        """Borrow an asset from margin account.

        Args:
            asset: Asset to borrow (e.g., 'ETH')
            amount: Amount to borrow

        Returns:
            Borrow ID if successful, None otherwise
        """
        try:
            max_borrowable = await self.get_max_borrowable(asset)
            if amount > max_borrowable:
                logger.error(
                    f"Cannot borrow {amount} {asset}: max {max_borrowable} available"
                )
                return None

            # In production: call Binance sapi/v1/margin/loan
            borrow_id = f"borrow_{asset}_{int(time.time())}"
            record = BorrowRecord(
                asset=asset,
                amount=amount,
                borrow_id=borrow_id,
                status=BorrowStatus.CONFIRMED,
            )
            self.active_borrows[borrow_id] = record

            logger.info(f"Borrowed {amount} {asset}, borrow_id={borrow_id}")
            return borrow_id

        except Exception as e:
            logger.error(f"Failed to borrow {amount} {asset}: {e}")
            return None

    async def repay(self, asset: str, amount: float) -> bool:
        """Repay a borrowed asset.

        Args:
            asset: Asset to repay
            amount: Amount to repay

        Returns:
            True if successful, False otherwise
        """
        try:
            # In production: call Binance sapi/v1/margin/repay
            # Find matching borrow record
            for borrow_id, record in self.active_borrows.items():
                if record.asset == asset and record.status == BorrowStatus.CONFIRMED:
                    if amount >= record.amount:
                        record.status = BorrowStatus.REPAID
                        record.repay_time = datetime.utcnow()
                        logger.info(f"Repaid {amount} {asset}, borrow_id={borrow_id}")
                        return True

            logger.warning(f"No active borrow found for {asset}")
            return False

        except Exception as e:
            logger.error(f"Failed to repay {amount} {asset}: {e}")
            return False


class ExecutionEngine:
    """Main order execution engine for spot margin trading.

    Responsibilities:
    - Order placement, cancellation, modification
    - Margin account management (borrow/repay)
    - Idempotent operations with client order IDs
    - Order status tracking and fill notifications
    - Trade history persistence with correlation IDs
    - Integration with RiskManager for validation gate
    """

    def __init__(
        self,
        binance_client: BinanceClient,
        risk_manager: RiskManager,
        config: ExecutionConfig,
        portfolio_manager: Optional[Any] = None,
    ):
        """Initialize execution engine.

        Args:
            binance_client: BinanceClient for API calls
            risk_manager: RiskManager for pre-order validation
            config: ExecutionConfig with execution parameters
            portfolio_manager: Optional PortfolioManager for position tracking
        """
        self.binance_client = binance_client
        self.risk_manager = risk_manager
        self.config = config
        self.portfolio_manager = portfolio_manager
        self.margin_manager = MarginManager(binance_client)

        # Order tracking
        self.pending_orders: Dict[str, Order] = {}  # client_order_id -> Order
        self.order_results: Dict[str, ExecutionResult] = {}  # client_order_id -> Result
        self.borrow_records: Dict[str, BorrowRecord] = {}  # asset -> BorrowRecord

        # Rate limiting
        self.last_order_time: float = 0.0
        self.min_order_interval = 1.0 / config.max_orders_per_second

        # Trade history (in-memory, synced to DB)
        self.trade_history: List[Trade] = []
        self.session_id = str(uuid.uuid4())

        # Symbol precision cache (loaded from exchange info)
        self._symbol_precision_cache: Dict[str, Dict[str, Any]] = {}

        logger.info(
            f"ExecutionEngine initialized with config: "
            f"timeout={config.order_timeout_seconds}s, "
            f"poll_interval={config.poll_interval_ms}ms, "
            f"margin_enabled={config.margin_enabled}"
        )

    async def execute_signal(self, signal: StrategySignal) -> ExecutionResult:
        """Execute a strategy signal (main entry point).

        Routes to pair execution for PAIR_ENTRY/PAIR_EXIT signals,
        otherwise uses legacy single-leg execution.

        Flow:
        1. Check if pair signal -> route to execute_pair_signal()
        2. Validate signal with RiskManager
        3. Create Order from signal
        4. Setup margin (if short)
        5. Place order
        6. Track status
        7. Record to database

        Args:
            signal: StrategySignal from strategy layer

        Returns:
            ExecutionResult with success/failure details
        """
        # Route pair signals to atomic pair execution
        if signal.is_pair_signal():
            return await self.execute_pair_signal(signal)

        # Legacy single-leg execution
        start_time = time.time()
        try:
            # Step 1: Risk validation gate
            risk_result = self.risk_manager.validate_signal(signal)
            if not risk_result.approved:
                logger.warning(
                    f"Signal rejected by risk manager: {risk_result.reasons}"
                )
                return ExecutionResult(
                    success=False,
                    error=f"Risk validation failed: {risk_result.reasons}",
                    correlation_id=signal.metadata.get("correlation_id", ""),
                )

            # Step 2: Create order from signal
            order = self._create_order_from_signal(signal)

            # Step 3: Setup margin if needed (short position)
            if order.side == "SELL" and self.config.margin_enabled:
                symbol_base = order.symbol.replace("USDT", "")  # "ETHUSDT" -> "ETH"
                borrow_amount = order.amount
                borrow_id = await self.margin_manager.borrow(symbol_base, borrow_amount)
                if not borrow_id:
                    logger.error(f"Failed to borrow {symbol_base} for short position")
                    return ExecutionResult(
                        success=False,
                        error=f"Margin borrow failed for {symbol_base}",
                        correlation_id=signal.metadata.get("correlation_id", ""),
                    )
                logger.info(f"Borrow confirmed: {borrow_id}")

            # Step 4: Place order
            execution_result = await self.place_order(order)

            # Track latency
            latency_seconds = time.time() - start_time
            try:
                execution_order_latency_seconds.labels(
                    symbol=order.symbol, order_type=order.order_type
                ).observe(latency_seconds)
            except Exception as e:
                logger.warning(f"Failed to record order latency metric: {e}")

            # Track order placement result
            try:
                if execution_result.success:
                    execution_orders_placed.labels(
                        symbol=order.symbol, order_type=order.order_type
                    ).inc()
                    if execution_result.filled_amount > 0:
                        execution_orders_filled.labels(
                            symbol=order.symbol, order_type=order.order_type
                        ).inc()
                else:
                    execution_orders_failed.labels(
                        symbol=order.symbol, order_type=order.order_type
                    ).inc()
            except Exception as e:
                logger.warning(f"Failed to record order status metric: {e}")

            # Step 5: Update risk manager if successful
            if execution_result.success:
                self.risk_manager.record_trade(
                    pair=(order.symbol, "USDT"),
                    side=order.side,
                    quantity=execution_result.filled_amount,
                    price=execution_result.average_price,
                )

            return execution_result

        except Exception as e:
            logger.exception(f"Error executing signal: {e}")
            return ExecutionResult(
                success=False,
                error=str(e),
                correlation_id=signal.metadata.get("correlation_id", ""),
            )

    async def execute_pair_signal(self, signal: StrategySignal) -> ExecutionResult:
        """Execute a pair trading signal atomically (both legs together).

        Flow for PAIR_ENTRY:
        1. Validate no active pair exists
        2. Validate signal with RiskManager
        3. Execute leg1 -> wait for fill
        4. Execute leg2 -> wait for fill
        5. If both succeed: Record to active_pairs table
        6. If leg2 fails after leg1 fills: Reverse leg1 immediately

        Flow for PAIR_EXIT:
        1. Validate active pair exists
        2. Execute both closing legs
        3. Update active_pairs status to CLOSED

        Args:
            signal: StrategySignal with PAIR_ENTRY or PAIR_EXIT

        Returns:
            ExecutionResult with success/failure details
        """
        start_time = time.time()

        try:
            if signal.signal == SignalType.PAIR_ENTRY:
                return await self._execute_pair_entry(signal, start_time)
            elif signal.signal == SignalType.PAIR_EXIT:
                return await self._execute_pair_exit(signal, start_time)
            else:
                return ExecutionResult(
                    success=False,
                    error=f"Invalid pair signal type: {signal.signal}",
                    correlation_id=str(signal.pair_id),
                )

        except Exception as e:
            logger.exception(f"Error executing pair signal: {e}")
            return ExecutionResult(
                success=False,
                error=str(e),
                correlation_id=str(signal.pair_id),
            )

    async def _execute_pair_entry(
        self, signal: StrategySignal, start_time: float
    ) -> ExecutionResult:
        """Execute pair entry (open new pair position).

        Args:
            signal: PAIR_ENTRY signal
            start_time: Timestamp when execution started

        Returns:
            ExecutionResult for the pair operation
        """
        pair_id = str(signal.pair_id)
        leg1 = signal.leg1
        leg2 = signal.leg2

        logger.info(
            f"Executing PAIR_ENTRY: {leg1.symbol} {leg1.side} + "
            f"{leg2.symbol} {leg2.side} (pair_id={pair_id})"
        )

        # Step 1: Check no active pair exists
        symbol1, symbol2 = signal.pair
        has_active = await ActivePairsCRUD.check_active_pair_exists(symbol1, symbol2)
        if has_active:
            logger.warning(f"Active pair already exists for {symbol1}/{symbol2}")
            return ExecutionResult(
                success=False,
                error=f"Active pair already exists for {symbol1}/{symbol2}",
                correlation_id=pair_id,
            )

        # Step 2: Risk validation
        risk_result = self.risk_manager.validate_signal(signal)
        if not risk_result.approved:
            logger.warning(
                f"Pair signal rejected by risk manager: {risk_result.reasons}"
            )
            return ExecutionResult(
                success=False,
                error=f"Risk validation failed: {risk_result.reasons}",
                correlation_id=pair_id,
            )

        # Extract beta (hedge ratio) from signal metadata
        beta = signal.metadata.get("beta") if signal.metadata else None
        if beta is not None:
            logger.info(f"Using hedge ratio beta={beta:.4f} for pair {pair_id}")

        # Step 3: Execute leg1
        leg1_order = await self._create_order_from_leg(leg1, pair_id, "leg1", beta=None)
        leg1_result = await self.place_order(leg1_order)

        if not leg1_result.success:
            logger.error(f"Leg1 failed: {leg1_result.error}")
            return ExecutionResult(
                success=False,
                error=f"Leg1 execution failed: {leg1_result.error}",
                correlation_id=pair_id,
            )

        logger.info(
            f"Leg1 filled: {leg1.symbol} {leg1.side} "
            f"qty={leg1_result.filled_amount} price={leg1_result.average_price}"
        )

        # Step 4: Execute leg2 (with beta hedge ratio)
        leg2_order = await self._create_order_from_leg(leg2, pair_id, "leg2", beta=beta)
        try:
            leg2_result = await self.place_order(leg2_order)
        except Exception as leg2_error:
            logger.error(
                f"Leg2 execution raised exception after leg1 success! Reversing leg1. Error: {leg2_error}"
            )
            # CRITICAL: Reverse leg1 immediately
            reversal_result = await self._reverse_leg(leg1, leg1_result, pair_id)

            if not reversal_result.success:
                logger.critical(
                    f"REVERSAL FAILED! Manual intervention required. "
                    f"pair_id={pair_id}, leg1={leg1.symbol} {leg1.side} "
                    f"qty={leg1_result.filled_amount}"
                )

            # Emit failure metric
            try:
                execution_pairs_failed.labels(
                    symbol1=leg1.symbol,
                    symbol2=leg2.symbol,
                    reason="leg2_exception_after_leg1",
                ).inc()
            except Exception as e:
                logger.warning(f"Failed to record pair failure metric: {e}")

            return ExecutionResult(
                success=False,
                error=f"Leg2 raised exception, leg1 reversed. Original error: {leg2_error}",
                correlation_id=pair_id,
            )

        if not leg2_result.success:
            logger.error(
                f"Leg2 failed after leg1 success! Reversing leg1. Error: {leg2_result.error}"
            )
            # CRITICAL: Reverse leg1 immediately
            reversal_result = await self._reverse_leg(leg1, leg1_result, pair_id)

            if not reversal_result.success:
                logger.critical(
                    f"REVERSAL FAILED! Manual intervention required. "
                    f"pair_id={pair_id}, leg1={leg1.symbol} {leg1.side} "
                    f"qty={leg1_result.filled_amount}"
                )

            # Emit failure metric
            try:
                execution_pairs_failed.labels(
                    symbol1=leg1.symbol,
                    symbol2=leg2.symbol,
                    reason="leg2_failed_after_leg1",
                ).inc()
            except Exception as e:
                logger.warning(f"Failed to record pair failure metric: {e}")

            return ExecutionResult(
                success=False,
                error=f"Leg2 failed, leg1 reversed. Original error: {leg2_result.error}",
                correlation_id=pair_id,
            )

        logger.info(
            f"Leg2 filled: {leg2.symbol} {leg2.side} "
            f"qty={leg2_result.filled_amount} price={leg2_result.average_price}"
        )

        # Step 5: Record to active_pairs table
        try:
            await ActivePairsCRUD.create_active_pair(
                pair_id=pair_id,
                symbol1=leg1.symbol,
                symbol2=leg2.symbol,
                leg1_side=leg1.side,
                leg1_quantity=leg1_result.filled_amount,
                leg1_price=leg1_result.average_price,
                leg1_order_id=leg1_result.order_id,
                leg1_client_order_id=leg1_result.client_order_id,
                leg2_side=leg2.side,
                leg2_quantity=leg2_result.filled_amount,
                leg2_price=leg2_result.average_price,
                leg2_order_id=leg2_result.order_id,
                leg2_client_order_id=leg2_result.client_order_id,
                z_score_entry=float(signal.z_score),
                correlation_entry=float(signal.correlation),
                beta=float(beta) if beta is not None else None,
                strategy="pairs_trading",
                session_id=self.session_id,
            )
            logger.info(f"Pair {pair_id} recorded to active_pairs table")
        except Exception as e:
            logger.error(f"CRITICAL: Failed to record pair {pair_id} to database: {e}")
            logger.error(
                f"Pair is OPEN on exchange but NOT TRACKED in database. "
                f"Manual reconciliation required: {leg1.symbol}/{leg2.symbol}"
            )
            # Return failure to prevent strategy from tracking this orphaned pair
            return ExecutionResult(
                success=False,
                error=f"Database recording failed: {e}. Pair open but untracked.",
                correlation_id=pair_id,
            )

        # Emit success metric
        try:
            execution_pairs_opened.labels(
                symbol1=leg1.symbol, symbol2=leg2.symbol
            ).inc()
        except Exception as e:
            logger.warning(f"Failed to record pair opened metric: {e}")

        # Step 6: Record to PortfolioManager
        if self.portfolio_manager:
            try:
                await self.portfolio_manager.record_pair_entry(
                    pair_id=pair_id,
                    symbol1=leg1.symbol,
                    symbol2=leg2.symbol,
                    leg1_side=leg1.side,
                    leg2_side=leg2.side,
                    leg1_quantity=leg1_result.filled_amount,
                    leg2_quantity=leg2_result.filled_amount,
                    leg1_price=leg1_result.average_price,
                    leg2_price=leg2_result.average_price,
                    z_score_entry=float(signal.z_score),
                    correlation_entry=float(signal.correlation),
                )
                logger.info(f"Pair {pair_id} recorded to PortfolioManager")
            except Exception as e:
                logger.error(f"Failed to record pair to PortfolioManager: {e}")

        latency_ms = (time.time() - start_time) * 1000

        return ExecutionResult(
            success=True,
            order_id=pair_id,
            client_order_id=pair_id,
            status="PAIR_OPEN",
            filled_amount=leg1_result.filled_amount + leg2_result.filled_amount,
            average_price=(leg1_result.average_price + leg2_result.average_price) / 2,
            latency_ms=latency_ms,
            correlation_id=pair_id,
        )

    async def _execute_pair_exit(
        self, signal: StrategySignal, start_time: float
    ) -> ExecutionResult:
        """Execute pair exit (close existing pair position).

        Args:
            signal: PAIR_EXIT signal
            start_time: Timestamp when execution started

        Returns:
            ExecutionResult for the pair operation
        """
        pair_id = str(signal.pair_id)

        logger.info(f"Executing PAIR_EXIT: pair_id={pair_id}")

        # Step 1: Get active pair details
        pair_data = await ActivePairsCRUD.get_active_pair_by_id(pair_id)
        if not pair_data:
            logger.error(f"Active pair {pair_id} not found")
            return ExecutionResult(
                success=False,
                error=f"Active pair {pair_id} not found",
                correlation_id=pair_id,
            )

        # Step 2: Create closing orders (reverse the entry positions)
        # If we entered BUY leg1, we exit with SELL leg1
        leg1_close_side = "SELL" if pair_data["leg1_side"] == "BUY" else "BUY"
        leg2_close_side = "SELL" if pair_data["leg2_side"] == "BUY" else "BUY"

        from src.strategies.base_strategy import PairLeg

        leg1_close = PairLeg(
            symbol=pair_data["symbol1"],
            side=leg1_close_side,
            quantity=float(pair_data["leg1_quantity"]),
        )
        leg2_close = PairLeg(
            symbol=pair_data["symbol2"],
            side=leg2_close_side,
            quantity=float(pair_data["leg2_quantity"]),
        )

        # Step 3: Execute closing trades
        leg1_order = await self._create_order_from_leg(
            leg1_close, pair_id, "leg1_close", beta=None
        )
        leg1_result = await self.place_order(leg1_order)

        leg2_order = await self._create_order_from_leg(
            leg2_close, pair_id, "leg2_close", beta=None
        )
        leg2_result = await self.place_order(leg2_order)

        # Calculate P&L (simplified)
        entry_value = float(pair_data["leg1_quantity"]) * float(
            pair_data["leg1_price"]
        ) + float(pair_data["leg2_quantity"]) * float(pair_data["leg2_price"])
        exit_value = (
            leg1_result.filled_amount * leg1_result.average_price
            + leg2_result.filled_amount * leg2_result.average_price
        )
        realized_pnl = exit_value - entry_value

        # Extract exit reason from signal metadata
        exit_reason = "MEAN_REVERSION"  # Default fallback
        if signal.metadata and "exit_reason" in signal.metadata:
            exit_reason = signal.metadata["exit_reason"]

        # Step 4: Update active_pairs table
        try:
            await ActivePairsCRUD.close_pair(
                pair_id=pair_id,
                z_score_exit=float(signal.z_score),
                exit_reason=exit_reason,
                realized_pnl=realized_pnl,
            )
            logger.info(
                f"Pair {pair_id} closed: P&L=${realized_pnl:.2f}, "
                f"z_score_exit={signal.z_score:.3f}, exit_reason={exit_reason}"
            )
        except Exception as e:
            logger.error(f"Failed to update pair closure in database: {e}")

        # Emit success metric
        try:
            execution_pairs_closed.labels(
                symbol1=pair_data["symbol1"],
                symbol2=pair_data["symbol2"],
                exit_reason=exit_reason.lower(),  # Metric labels typically lowercase
            ).inc()
        except Exception as e:
            logger.warning(f"Failed to record pair closed metric: {e}")

        # Step 5: Record to PortfolioManager
        if self.portfolio_manager:
            try:
                await self.portfolio_manager.record_pair_exit(
                    pair_id=pair_id,
                    leg1_exit_price=leg1_result.average_price,
                    leg2_exit_price=leg2_result.average_price,
                )
                logger.info(f"Pair {pair_id} exit recorded to PortfolioManager")
            except Exception as e:
                logger.error(f"Failed to record pair exit to PortfolioManager: {e}")

        latency_ms = (time.time() - start_time) * 1000

        return ExecutionResult(
            success=leg1_result.success and leg2_result.success,
            order_id=pair_id,
            client_order_id=pair_id,
            status="PAIR_CLOSED",
            filled_amount=leg1_result.filled_amount + leg2_result.filled_amount,
            average_price=(leg1_result.average_price + leg2_result.average_price) / 2,
            latency_ms=latency_ms,
            correlation_id=pair_id,
        )

    async def _reverse_leg(
        self, leg: "PairLeg", leg_result: ExecutionResult, pair_id: str
    ) -> ExecutionResult:
        """Reverse a filled leg (place opposite order to undo position).

        Args:
            leg: Original PairLeg that was filled
            leg_result: ExecutionResult from the filled leg
            pair_id: Pair identifier for correlation

        Returns:
            ExecutionResult for the reversal trade
        """
        from src.strategies.base_strategy import PairLeg

        # Create opposite order
        reverse_side = "SELL" if leg.side == "BUY" else "BUY"
        reverse_leg = PairLeg(
            symbol=leg.symbol,
            side=reverse_side,
            quantity=leg_result.filled_amount,  # Use actual filled amount
        )

        logger.warning(
            f"REVERSING LEG: {reverse_leg.symbol} {reverse_leg.side} "
            f"qty={reverse_leg.quantity} (pair_id={pair_id})"
        )

        # Place reversal order (market order for speed)
        reversal_order = await self._create_order_from_leg(
            reverse_leg, pair_id, "reversal", beta=None
        )
        reversal_order.order_type = "market"  # Force market order

        try:
            reversal_result = await self.place_order(reversal_order)
        except Exception as reversal_error:
            logger.critical(
                f"LEG REVERSAL RAISED EXCEPTION: {reverse_leg.symbol} {reverse_leg.side} "
                f"qty={reverse_leg.quantity}. Error: {reversal_error}. "
                f"MANUAL INTERVENTION REQUIRED!"
            )
            return ExecutionResult(
                success=False,
                error=f"Reversal raised exception: {reversal_error}",
                correlation_id=pair_id,
            )

        if reversal_result.success:
            logger.info(
                f"Leg reversal successful: {reverse_leg.symbol} {reverse_leg.side} "
                f"qty={reversal_result.filled_amount}"
            )
        else:
            logger.critical(
                f"LEG REVERSAL FAILED: {reverse_leg.symbol} {reverse_leg.side} "
                f"qty={reverse_leg.quantity}. Error: {reversal_result.error}. "
                f"MANUAL INTERVENTION REQUIRED!"
            )

        # Emit Prometheus metric
        try:
            execution_pair_reversals_total.labels(
                symbol=leg.symbol, leg="leg1" if "leg1" in pair_id else "leg2"
            ).inc()
        except Exception as e:
            logger.warning(f"Failed to record reversal metric: {e}")

        return reversal_result

    async def _create_order_from_leg(
        self,
        leg: "PairLeg",
        pair_id: str,
        leg_label: str,
        is_pair_trade: bool = True,
        beta: Optional[float] = None,
    ) -> Order:
        """Create Order from PairLeg specification.

        Args:
            leg: PairLeg with symbol, side, optional quantity/price
            pair_id: Pair correlation ID
            leg_label: Label for this leg (e.g., "leg1", "leg2", "reversal")
            is_pair_trade: If True, use half of position_size_usd for this leg
            beta: Hedge ratio for leg2 quantity adjustment (leg1_price = beta * leg2_price)

        Returns:
            Order ready for placement
        """
        # Calculate quantity if not provided
        if leg.quantity is None:
            # Apply beta only for leg2 during quantity calculation
            beta_for_calc = beta if "leg2" in leg_label else None
            calculated_qty = await self._calculate_quantity(
                leg.symbol, is_pair_trade=is_pair_trade, beta=beta_for_calc
            )
            quantity = calculated_qty  # Fallback
        else:
            quantity = leg.quantity

        order = Order(
            symbol=leg.symbol,
            side=leg.side,
            amount=quantity,
            # quote_amount=self.config.position_size_usd,
            order_type="LIMIT" if leg.price else "MARKET",
            price=leg.price,
            correlation_id=f"{pair_id}:{leg_label}",
        )

        logger.debug(
            f"Created order from leg: {order.symbol} {order.side} "
            f"qty={order.amount} (correlation_id={order.correlation_id})"
        )

        return order

    async def place_order(self, order: Order) -> ExecutionResult:
        """Place a new order with idempotency and status tracking.

        Args:
            order: Order to place

        Returns:
            ExecutionResult with placement outcome
        """
        start_time = time.time()

        try:
            # Rate limiting
            time_since_last = time.time() - self.last_order_time
            if time_since_last < self.min_order_interval:
                await asyncio.sleep(self.min_order_interval - time_since_last)
            self.last_order_time = time.time()

            # Track order
            self.pending_orders[order.client_order_id] = order

            # Call BinanceClient with client_order_id for idempotency
            api_response = await self.binance_client.create_order(
                symbol=order.symbol,
                order_type=order.order_type,
                side=order.side.lower(),  # 'BUY' -> 'buy'
                amount=order.amount,
                price=order.price,
                # quote_amount=order.quote_amount,
                params={"new_client_order_id": order.client_order_id},
            )

            if not api_response.success:
                logger.error(f"Order placement failed: {api_response.error}")
                return ExecutionResult(
                    success=False,
                    client_order_id=order.client_order_id,
                    error=str(api_response.error),
                    latency_ms=api_response.latency_ms,
                )

            # Extract order ID from response and convert to string for database compatibility
            order_id = str(api_response.data["order_id"])

            # Poll for order status
            status_result = await self._poll_order_status(
                order_id or order.client_order_id, order.symbol
            )

            latency_ms = (time.time() - start_time) * 1000

            # Record to trade history
            if status_result.get("filled_amount", 0) > 0:
                trade = Trade(
                    symbol=order.symbol,
                    side=order.side,
                    quantity=status_result["filled_amount"],
                    price=status_result["average_price"],
                    commission=status_result["commission"],
                    order_id=order_id or "",
                    client_order_id=order.client_order_id,
                    correlation_id=order.correlation_id,
                    session_id=self.session_id,
                )
                self.trade_history.append(trade)
                logger.info(
                    f"Trade recorded: {trade.symbol} {trade.side} {trade.quantity}"
                )

                # Record to portfolio manager if available
                if self.portfolio_manager:
                    try:
                        await self.portfolio_manager.record_trade(
                            symbol=trade.symbol,
                            side=trade.side,
                            quantity=trade.quantity,
                            price=trade.price,
                            commission=trade.commission,
                            correlation_id=trade.correlation_id,
                        )
                        logger.debug(
                            f"Portfolio updated: {trade.symbol} {trade.side} {trade.quantity}"
                        )
                    except Exception as e:
                        logger.error(f"Failed to record trade in portfolio: {e}")

            result = ExecutionResult(
                success=status_result.get("status") == OrderStatus.FILLED.value,
                order_id=order_id,
                client_order_id=order.client_order_id,
                status=status_result.get("status", OrderStatus.FAILED.value),
                filled_amount=status_result.get("filled_amount", 0),
                average_price=status_result.get("average_price", 0),
                latency_ms=latency_ms,
                correlation_id=order.correlation_id,
            )

            self.order_results[order.client_order_id] = result

            logger.info(
                f"Order executed: {order.symbol} {order.side} "
                f"(filled={result.filled_amount}, latency={latency_ms:.0f}ms)"
            )

            return result

        except Exception as e:
            logger.exception(f"Exception placing order: {e}")
            return ExecutionResult(
                success=False,
                client_order_id=order.client_order_id,
                error=str(e),
                latency_ms=(time.time() - start_time) * 1000,
            )

    async def cancel_order(self, order_id: str, symbol: str) -> ExecutionResult:
        """Cancel an existing order.

        Args:
            order_id: Order ID to cancel
            symbol: Trading symbol

        Returns:
            ExecutionResult with cancellation outcome
        """
        try:
            start_time = time.time()

            response = await self.binance_client.cancel_order(symbol, order_id)

            latency_ms = (time.time() - start_time) * 1000

            return ExecutionResult(
                success=response.success,
                order_id=order_id,
                status=(
                    OrderStatus.CANCELLED.value
                    if response.success
                    else OrderStatus.FAILED.value
                ),
                latency_ms=latency_ms,
                error=str(response.error) if response.error else None,
            )

        except Exception as e:
            logger.exception(f"Exception cancelling order: {e}")
            return ExecutionResult(
                success=False,
                order_id=order_id,
                error=str(e),
            )

    async def _poll_order_status(self, order_id: str, symbol: str) -> Dict[str, Any]:
        """Poll order status until filled or timeout.

        Args:
            order_id: Order ID to track
            symbol: Trading symbol

        Returns:
            Dict with status, filled_amount, average_price, commission
        """
        start_time = time.time()
        poll_interval = self.config.poll_interval_ms / 1000.0  # Convert to seconds

        while time.time() - start_time < self.config.order_timeout_seconds:
            try:
                await asyncio.sleep(poll_interval)

                # Fetch order status from Binance API
                response = await self.binance_client.fetch_order(symbol, order_id)

                if not response.success or not response.data:
                    logger.debug(f"Failed to fetch order status: {response.error}")
                    continue

                order_data = response.data

                # Map Binance order status to our OrderStatus enum
                # Binance statuses: NEW, PARTIALLY_FILLED, FILLED, CANCELED, REJECTED, EXPIRED
                binance_status = order_data.get("status", "").upper()

                if binance_status == "FILLED":
                    # Order completely filled
                    filled_qty = float(order_data["executed_qty"])
                    cumulative_quote = float(order_data["cummulative_quote_qty"])
                    avg_price = cumulative_quote / filled_qty if filled_qty > 0 else 0.0

                    # Calculate commission (sum all fills if available)
                    commission = 0.0
                    if "fills" in order_data:
                        for fill in order_data["fills"]:
                            commission += float(fill.get("commission", 0))

                    return {
                        "status": OrderStatus.FILLED.value,
                        "filled_amount": filled_qty,
                        "average_price": avg_price,
                        "commission": commission,
                    }

                elif binance_status == "PARTIALLY_FILLED":
                    # Continue polling for partial fills
                    filled_qty = float(order_data["executed_qty"])
                    logger.debug(f"Order {order_id} partially filled: {filled_qty}")
                    continue

                elif binance_status in ("CANCELED", "CANCELLED"):
                    # Order was cancelled
                    filled_qty = float(order_data["executed_qty"])
                    if filled_qty > 0:
                        # Partial fill before cancellation
                        cumulative_quote = float(order_data["cummulative_quote_qty"])
                        avg_price = (
                            cumulative_quote / filled_qty if filled_qty > 0 else 0.0
                        )
                        return {
                            "status": OrderStatus.PARTIALLY_FILLED.value,
                            "filled_amount": filled_qty,
                            "average_price": avg_price,
                            "commission": 0.0,
                        }
                    else:
                        return {
                            "status": OrderStatus.CANCELLED.value,
                            "filled_amount": 0.0,
                            "average_price": 0.0,
                            "commission": 0.0,
                        }

                elif binance_status in ("REJECTED", "EXPIRED"):
                    # Order failed or expired
                    return {
                        "status": (
                            OrderStatus.FAILED.value
                            if binance_status == "REJECTED"
                            else OrderStatus.EXPIRED.value
                        ),
                        "filled_amount": 0.0,
                        "average_price": 0.0,
                        "commission": 0.0,
                    }

                elif binance_status == "NEW":
                    # Order still pending, continue polling
                    logger.debug(f"Order {order_id} still pending")
                    continue

                else:
                    # Unknown status
                    logger.warning(f"Unknown order status: {binance_status}")
                    continue

            except Exception as e:
                logger.debug(f"Error polling order status: {e}")
                await asyncio.sleep(poll_interval)

        # Timeout - order didn't fill within configured time
        logger.warning(
            f"Order {order_id} did not fill within timeout ({self.config.order_timeout_seconds}s)"
        )
        return {
            "status": OrderStatus.EXPIRED.value,
            "filled_amount": 0.0,
            "average_price": 0.0,
            "commission": 0.0,
        }

    def _create_order_from_signal(self, signal: StrategySignal) -> Order:
        """Create Order object from StrategySignal.

        Args:
            signal: StrategySignal from strategy layer

        Returns:
            Order ready for placement
        """
        # Map signal type to order side
        side = "BUY" if signal.signal == SignalType.BUY else "SELL"

        # Extract symbol (pair is tuple like ('BTCUSDT', 'ETHUSDT'))
        symbol = (
            signal.pair[0] if isinstance(signal.pair, (list, tuple)) else signal.pair
        )

        # Use configured position size
        # Note: quantity will be calculated dynamically in place_order based on current price
        # For now, we use a placeholder and rely on quote_amount for market orders

        order = Order(
            symbol=symbol,
            side=side,
            amount=0.01,
            # quote_amount=self.config.position_size_usd,
            order_type=self.config.default_order_type,
            price=None,  # Will use market price
            correlation_id=signal.metadata.get("correlation_id", str(signal.timestamp)),
        )

        return order

    async def _calculate_quantity(
        self, symbol: str, is_pair_trade: bool = False, beta: Optional[float] = None
    ) -> Optional[float]:
        """Calculate order quantity based on current market price.

        Fetches current ticker price from Binance and calculates quantity
        based on configured position size in USD. For pair trades, uses
        half of position_size_usd per leg.

        Args:
            symbol: Trading symbol (e.g., 'BTCUSDT')
            is_pair_trade: If True, use half of position_size_usd
            beta: Hedge ratio to apply (for leg2 only, multiplies quantity)

        Returns:
            Order quantity in base asset, or None if price fetch fails
        """
        try:
            # Fetch current ticker price
            ticker_response = await self.binance_client.fetch_ticker(symbol)

            if not ticker_response.success or not ticker_response.data:
                logger.error(
                    f"Failed to fetch ticker for {symbol}: {ticker_response.error}"
                )
                return None

            # Extract last price from ticker data
            # binance-connector returns dict with 'last_price' key
            last_price = float(ticker_response.data.get("last_price", 0))

            if last_price <= 0:
                logger.error(f"Invalid price for {symbol}: {last_price}")
                return None

            # Calculate quantity: position_size_usd / current_price
            # For pair trades, use half the position size per leg
            effective_position_size = (
                self.config.position_size_usd / 2
                if is_pair_trade
                else self.config.position_size_usd
            )
            raw_quantity = effective_position_size / last_price

            # Apply beta (hedge ratio) for leg2 BEFORE rounding
            # Beta represents: symbol1_price = beta * symbol2_price
            # To hedge, leg2_quantity should be multiplied by beta
            if beta is not None:
                raw_quantity = raw_quantity * abs(beta)
                logger.debug(
                    f"Applied beta hedge ratio {beta:.4f} to {symbol}: "
                    f"base_qty={effective_position_size / last_price:.6f} -> "
                    f"hedged_qty={raw_quantity:.6f}"
                )

            # Fetch symbol precision if not cached
            if symbol not in self._symbol_precision_cache:
                await self._fetch_symbol_precision(symbol)

            # Round quantity to appropriate precision to avoid Binance errors
            quantity = self._round_quantity(raw_quantity, symbol)

            logger.debug(
                f"Calculated quantity for {symbol}: "
                f"${effective_position_size} / ${last_price:.2f} = {raw_quantity:.8f} "
                f"→ rounded to {quantity:.8f} (pair_trade={is_pair_trade}, beta={beta})"
            )

            return quantity

        except Exception as e:
            logger.error(f"Error calculating quantity for {symbol}: {e}", exc_info=True)
            return None

    def _round_quantity(self, quantity: float, symbol: str) -> float:
        """Round quantity to appropriate precision for Binance.

        Binance has different step sizes for different symbols to avoid
        "Filter failure: LOT_SIZE" errors. This method fetches precision
        from cached exchange info or uses conservative defaults.

        Args:
            quantity: Raw calculated quantity
            symbol: Trading symbol (e.g., 'BTCUSDT')

        Returns:
            Rounded quantity that meets Binance precision requirements
        """
        from decimal import ROUND_DOWN, Decimal

        # Try to get precision from cache
        precision_info = self._symbol_precision_cache.get(symbol)

        if precision_info:
            # Use stepSize from LOT_SIZE filter
            step_size = precision_info.get("stepSize", "0.01")

            # Round down to nearest step size
            decimal_qty = Decimal(str(quantity))
            decimal_step = Decimal(str(step_size))

            # Calculate: floor(quantity / stepSize) * stepSize
            rounded = float((decimal_qty // decimal_step) * decimal_step)

            logger.debug(
                f"Rounded quantity for {symbol}: {quantity:.8f} → {rounded:.8f} "
                f"(stepSize={step_size})"
            )
        else:
            # Fallback: use conservative default (2 decimals)
            # This will be used on first order, then cache will be populated
            logger.warning(
                f"No precision info cached for {symbol}, using default 2 decimals. "
                f"Consider calling _fetch_symbol_precision() first."
            )
            decimal_qty = Decimal(str(quantity))
            rounded = float(decimal_qty.quantize(Decimal("0.01"), rounding=ROUND_DOWN))

        return rounded

    async def _fetch_symbol_precision(self, symbol: str) -> None:
        """Fetch and cache symbol precision info from Binance exchange info.

        Args:
            symbol: Trading symbol (e.g., 'BTCUSDT')
        """
        try:
            response = await self.binance_client.get_exchange_info(symbol=symbol)

            if not response.success or not response.data:
                logger.warning(
                    f"Failed to fetch exchange info for {symbol}: {response.error}"
                )
                return

            # Extract symbol info from response
            symbols = response.data.get("symbols", [])
            if not symbols:
                logger.warning(f"No symbol info found for {symbol}")
                return

            symbol_info = symbols[0]

            # Find LOT_SIZE filter which contains stepSize
            filters = symbol_info.get("filters", [])
            lot_size_filter = next(
                (
                    f
                    for f in filters
                    if f["actual_instance"]["filter_type"] == "LOT_SIZE"
                ),
                None,
            )["actual_instance"]

            if lot_size_filter:
                step_size = lot_size_filter["step_size"]
                min_qty = lot_size_filter["min_qty"]
                max_qty = lot_size_filter["max_qty"]

                self._symbol_precision_cache[symbol] = {
                    "stepSize": step_size,
                    "minQty": min_qty,
                    "maxQty": max_qty,
                    "baseAssetPrecision": symbol_info.get("base_asset_precision", 8),
                    "quotePrecision": symbol_info.get("quote_asset_precision", 8),
                }

                logger.debug(
                    f"Cached precision for {symbol}: stepSize={step_size}, "
                    f"minQty={min_qty}, maxQty={max_qty}"
                )
            else:
                logger.warning(f"LOT_SIZE filter not found for {symbol}")

        except Exception as e:
            logger.error(
                f"Error fetching symbol precision for {symbol}: {e}", exc_info=True
            )

    async def store_trades_to_database(self) -> int:
        """Persist trade history to TimescaleDB.

        Returns:
            Number of trades stored
        """
        if not self.trade_history:
            return 0

        try:
            # In production: call TradesCRUD.insert_trades()
            # For now, just log
            logger.info(f"Would store {len(self.trade_history)} trades to database")
            count = len(self.trade_history)
            self.trade_history.clear()
            return count

        except Exception as e:
            logger.error(f"Failed to store trades: {e}")
            return 0

    def get_open_orders(self) -> List[Order]:
        """Get all pending orders.

        Returns:
            List of Order objects with status PENDING
        """
        return list(self.pending_orders.values())

    def get_order_result(self, client_order_id: str) -> Optional[ExecutionResult]:
        """Get execution result for a placed order.

        Args:
            client_order_id: Client order ID

        Returns:
            ExecutionResult if found, None otherwise
        """
        return self.order_results.get(client_order_id)

    def record_trade(
        self,
        symbol: str,
        side: str,
        quantity: float,
        price: float,
        commission: float = 0.0,
    ) -> None:
        """Manually record a trade (for testing or external fills).

        Args:
            symbol: Trading symbol
            side: BUY or SELL
            quantity: Quantity filled
            price: Fill price
            commission: Trading commission
        """
        trade = Trade(
            symbol=symbol,
            side=side,
            quantity=quantity,
            price=price,
            commission=commission,
            order_id="manual",
            client_order_id="manual",
            correlation_id="manual",
            session_id=self.session_id,
        )
        self.trade_history.append(trade)
