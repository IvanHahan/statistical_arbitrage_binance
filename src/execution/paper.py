"""Paper execution engine for backtesting and simulation."""

import random
from typing import List, Optional

from src.domain import Order, TradeLeg
from src.execution.base import BaseExecutionEngine, ExecutionConfig
from src.position_manager import BasePositionManager
from src.streams.consumer import BaseConsumer
from src.streams.publisher import BasePublisher
from src.utils.logging import logger


class PaperExecutionEngine(BaseExecutionEngine):
    """Execution engine for paper trading and backtesting.

    Simulates order fills locally using signal prices with optional slippage.
    Does NOT use any exchange API - purely local simulation.
    Registers trades to position manager for P&L tracking.

    Attributes:
        slippage_bps: Simulated slippage in basis points
    """

    def __init__(
        self,
        config: ExecutionConfig,
        position_manager: Optional[BasePositionManager] = None,
        consumer: Optional[BaseConsumer] = None,
        publisher: Optional[BasePublisher] = None,
    ):
        """Initialize PaperExecutionEngine.

        Args:
            config: ExecutionConfig with validation parameters
            position_manager: Optional PositionManager for syncing positions
            consumer: Optional BaseConsumer for listening to signal streams
            publisher: Optional BasePublisher for publishing execution results

        Note:
            Does NOT require a BinanceClient - no exchange API calls.
        """
        super().__init__(config, position_manager, consumer, publisher)
        self.slippage_bps = config.slippage_bps
        logger.info(
            f"PaperExecutionEngine initialized "
            f"(slippage={self.slippage_bps}bps, budget=${config.position_budget_usd})"
        )

    async def _execute_leg(self, leg: TradeLeg, idx: int, leg_budget: float) -> Order:
        """Simulate execution of a single trade leg.

        Calculates fill price with slippage applied in the direction
        unfavorable to the trader (higher for BUY, lower for SELL).

        Args:
            leg: TradeLeg to simulate
            idx: Index of the leg in the signal
            leg_budget: USD budget allocated to this leg

        Returns:
            Simulated filled Order object
        """
        # Calculate quantity from USD target and expected price
        quantity = leg.quantity or leg_budget / leg.price

        # Apply slippage (unfavorable direction for trader)
        # Random slippage between 0 and max slippage_bps
        actual_slippage_bps = random.uniform(0, self.slippage_bps)
        slippage_multiplier = actual_slippage_bps / 10000.0

        if leg.side == "BUY":
            # Slippage makes buy price higher
            fill_price = leg.price * (1 + slippage_multiplier)
        else:
            # Slippage makes sell price lower
            fill_price = leg.price * (1 - slippage_multiplier)

        # Simulate execution latency (1-50ms)
        simulated_latency_ms = random.randint(1, 50)

        logger.debug(
            f"Simulating leg {idx}: {leg.side} {quantity} {leg.symbol} "
            f"@ {fill_price:.6f} (expected: {leg.price:.6f}, slippage: {actual_slippage_bps:.2f}bps)"
        )

        # Create filled Order object
        order = Order(
            symbol=leg.symbol,
            side=leg.side,
            qty=quantity,
            order_type="market",
            market="futures" if self.config.client_type == "futures" else "spot",
            client_order_id=leg.id,
            order_id=f"SIM-{leg.id}",
            status="FILLED",
            filled_qty=quantity,
            avg_price=fill_price,
            commission=quantity * fill_price * 0.0004,  # Simulate 0.04% commission
            latency_ms=simulated_latency_ms,
        )

        return order

    async def _rollback(self, filled_orders: List[Order], execution_id: str) -> None:
        """Simulate rollback of filled orders.

        In paper trading mode, rollback is a no-op since no real orders exist.
        Just logs the rollback for tracking purposes.

        Args:
            filled_orders: List of Order objects that were simulated
            execution_id: Execution ID for logging context
        """
        for idx, order in enumerate(filled_orders):
            reverse_side = "SELL" if order.side == "BUY" else "BUY"
            logger.warning(
                f"Execution {execution_id}: Simulated rollback leg {idx} - "
                f"{reverse_side} {order.filled_qty} {order.symbol} (no real orders to cancel)"
            )
