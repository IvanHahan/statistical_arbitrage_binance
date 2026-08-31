"""Exchange execution engine that places orders via exchange API."""

import asyncio
import random
import time
import uuid
from typing import TYPE_CHECKING, List, Literal, Optional

from src.domain import Order, TradeLeg
from src.execution.base import BaseExecutionEngine, ConfigurationError, ExecutionConfig
from src.utils.logging import logger

if TYPE_CHECKING:
    from src.domain import SymbolInfo
    from src.infra.exchange import BinanceClient


class ExchangeExecutionEngine(BaseExecutionEngine):
    """Execution engine that places orders via exchange API.

    Works with both mainnet (real money) and testnet (paper money).
    Places actual orders on the exchange and polls for fill status.
    Implements rollback by placing offsetting orders on failure.

    Attributes:
        client: BinanceClient instance for placing/canceling orders
    """

    def __init__(
        self,
        client: "BinanceClient",
        config: ExecutionConfig,
    ):
        super().__init__(config)
        self.client = client
        self._symbol_info_cache: dict[str, SymbolInfo] = {}
        self._symbol_leverage_cache: dict[str, tuple[int, str]] = {}
        self._leverage_cache_loaded = False
        self._validate_config()
        logger.info(
            f"ExchangeExecutionEngine initialized with {config.client_type} client "
            f"(timeout={config.order_timeout_seconds}s, retries={config.max_retries})"
        )
        if self.config.dry_run:
            logger.warning(
                "DRY-RUN MODE IS ACTIVE (EXECUTION__DRY_RUN=true). "
                "Orders will be simulated, not placed. "
                "Positions will be in memory only. "
                "To disable, set EXECUTION__DRY_RUN=false and restart."
            )

    def _validate_config(self) -> None:
        """Validate configuration matches expected constraints.

        Raises:
            ConfigurationError: If futures config is missing leverage/margin_mode,
                               or if spot config incorrectly includes them
        """
        if self.config.client_type == "futures":
            if self.config.leverage_ratio is None:
                raise ConfigurationError(
                    "Futures client requires leverage_ratio to be set"
                )
            if self.config.margin_mode not in ["ISOLATED", "CROSSED"]:
                raise ConfigurationError(
                    "Futures client requires margin_mode to be "
                    f"'ISOLATED' or 'CROSSED', got {self.config.margin_mode}"
                )
        elif self.config.client_type == "spot":
            if self.config.leverage_ratio is not None:
                raise ConfigurationError("Spot client does not support leverage_ratio")
            if self.config.margin_mode is not None:
                raise ConfigurationError("Spot client does not support margin_mode")

    async def _load_leverage_cache(self) -> None:
        """Load leverage/margin state for all symbols from account info.

        Called once on the first futures trade.  A single ``futures_account``
        call (weight 5) returns every symbol’s leverage and margin type, even
        those without an open position, so we populate the cache in one shot.
        """
        if self._leverage_cache_loaded:
            return
        account = await self.client.account_info()
        if account.positions:
            for pos in account.positions:
                self._symbol_leverage_cache[pos.symbol] = (
                    pos.leverage,
                    pos.margin_type,
                )
        self._leverage_cache_loaded = True

    async def _ensure_leverage_and_margin(self, symbol: str) -> None:
        """Set leverage and margin type for a symbol only when needed."""
        assert self.config.leverage_ratio is not None
        assert self.config.margin_mode is not None

        if not self._leverage_cache_loaded:
            await self._load_leverage_cache()

        desired_leverage = int(self.config.leverage_ratio)
        desired_margin = self.config.margin_mode

        current = self._symbol_leverage_cache.get(symbol)

        if current is None:
            # Symbol not in account response — set both to be safe.
            await self.client.set_leverage(symbol=symbol, leverage=desired_leverage)
            await self.client.set_margin_type(symbol=symbol, margin_type=desired_margin)
            self._symbol_leverage_cache[symbol] = (desired_leverage, desired_margin)
            return

        current_leverage, current_margin = current
        if current_leverage != desired_leverage:
            await self.client.set_leverage(symbol=symbol, leverage=desired_leverage)
            self._symbol_leverage_cache[symbol] = (desired_leverage, current_margin)

        if current_margin != desired_margin:
            await self.client.set_margin_type(symbol=symbol, margin_type=desired_margin)
            self._symbol_leverage_cache[symbol] = (desired_leverage, desired_margin)

    async def _execute_leg(self, leg: TradeLeg, idx: int) -> Order:
        """Execute a single trade leg via the exchange client.

        Args:
            leg: TradeLeg to execute
            idx: Index of the leg in the signal
            leg_budget: USD budget allocated to this leg

        Returns:
            Filled Order object
        """
        if self.config.dry_run:
            return await self._execute_leg_dry_run(leg, idx)

        start_time = time.time()
        order_time_ms = int(start_time * 1000)

        # Create Order object
        order = Order(
            symbol=leg.symbol,
            side=leg.side,
            quote_qty=leg.quote_qty,
            qty=leg.quantity,
            order_type="market",
            market="futures" if self.config.client_type == "futures" else "spot",
            client_order_id=leg.id,
        )

        order = await self._calibrate_order(order, expected_price=leg.price)

        # For futures, the configured leverage and margin mode must be in
        # effect before the first order is placed. The default 1x leverage
        # at account open causes -2019 "Margin is insufficient" for sized
        # legs (T-014).
        if self.config.client_type == "futures":
            await self._ensure_leverage_and_margin(leg.symbol)

        # Place market order via client. The synchronous place_order
        # response usually already contains the final avg_price for a
        # market order. Fill-price recovery from userTrades (for the
        # Binance testnet's avgPrice=0 quirk) lives in
        # _poll_order_status -> fetch_order, which is the natural
        # observation point. See T-032.
        order = await self.client.place_order(order)

        if not order.order_id:
            raise RuntimeError(
                f"place_order returned no order_id for {leg.symbol}; "
                f"cannot proceed with polling or recovery"
            )

        filled_order = await self._poll_order_status(
            order.order_id, order.symbol, order_time_ms=order_time_ms
        )

        # Belt-and-braces: if avgPrice is still 0 after _poll_order_status's
        # recovery, log a loud error so the operator knows. The defensive
        # guard in TradingService._persist_open_position refuses to persist
        # positions with entry_price=0.
        if filled_order.avg_price == 0 and filled_order.filled_qty > 0:
            logger.error(
                f"Order {order.order_id} for {leg.symbol} returned "
                f"avg_price=0 with filled_qty={filled_order.filled_qty} "
                f"after userTrades recovery. Position will be refused by "
                f"create_position. Manual reconciliation required."
            )

        filled_order.latency_ms = int((time.time() - start_time) * 1000)
        return filled_order

    async def _execute_leg_dry_run(self, leg: TradeLeg, idx: int) -> Order:
        """Stubbed order for dry-run mode (ADR-015 D2).

        Fabricates a ``FILLED`` ``Order`` with a ``DRYRUN-<uuid>`` prefix so
        the downstream ``TradeManager`` + position manager see a realistic
        fill. No real order is placed; no leverage / margin type is changed;
        no order status is polled. The fill price defaults to ``leg.price``;
        if ``self.client.fetch_book_ticker(leg.symbol)`` succeeds the best
        ask (BUY) or best bid (SELL) is used for fill realism — the request
        is best-effort and falls back to ``leg.price`` on failure.

        Uses ``fetch_book_ticker`` (``/fapi/v1/ticker/bookTicker``) rather
        than ``fetch_order_book`` (``/fapi/v1/depth``) because the depth
        endpoint requires ``limit ∈ {5, 10, 20, 50, 100, 500, 1000}`` —
        ``limit=1`` is rejected with ``-4021``, which would otherwise
        retry 3× and poison the circuit breaker. See
        :data:`_NON_RETRYABLE_CLIENT_CODES` and TRACKER T-039g.

        Args:
            leg: TradeLeg to simulate
            idx: Index of the leg in the signal (unused; reserved for future
                per-leg log enrichment)

        Returns:
            Filled Order object with ``order_id`` prefixed ``DRYRUN-``.
        """
        avg_price = leg.price if leg.price is not None else 0.0
        try:
            ticker = await self.client.fetch_book_ticker(symbol=leg.symbol)
            if leg.side == "BUY":
                ask_price = ticker.get("ask_price") if ticker else None
                if ask_price is not None and float(ask_price) > 0:
                    avg_price = float(ask_price)
            elif leg.side == "SELL":
                bid_price = ticker.get("bid_price") if ticker else None
                if bid_price is not None and float(bid_price) > 0:
                    avg_price = float(bid_price)
        except Exception as e:
            logger.debug(
                f"[DRY-RUN] bookTicker pull failed for {leg.symbol} "
                f"({type(e).__name__}: {e}); falling back to leg.price={leg.price}"
            )

        filled_qty = leg.quantity or 0.0
        if filled_qty <= 0 and leg.quote_qty and avg_price > 0:
            filled_qty = leg.quote_qty / avg_price

        order = Order(
            symbol=leg.symbol,
            side=leg.side,
            quote_qty=leg.quote_qty,
            qty=filled_qty or leg.quantity,
            order_type="market",
            market="futures" if self.config.client_type == "futures" else "spot",
            client_order_id=leg.id,
            order_id=f"DRYRUN-{uuid.uuid4().hex[:12]}",
            status="FILLED",
            filled_qty=filled_qty,
            avg_price=avg_price,
            commission=filled_qty * avg_price * 0.0004,
            latency_ms=random.randint(1, 50),
        )

        logger.info(
            f"[DRY-RUN] Would have placed {leg.side} {order.qty} {leg.symbol} "
            f"@ {avg_price}"
        )

        return order

    async def _rollback(self, filled_orders: List[Order], execution_id: str) -> None:
        """Reverse all filled orders to maintain atomicity.

        Places offsetting orders for each filled leg (BUY -> SELL, SELL -> BUY)
        to close positions. In dry-run mode, no real orders were ever
        placed, so rollback is a no-op (a warning log is emitted per ADR-015 D2).

        Args:
            filled_orders: List of Order objects that were successfully filled
            execution_id: Execution ID for logging context
        """
        if self.config.dry_run:
            logger.warning(
                f"Execution {execution_id}: [DRY-RUN] Rollback is a no-op "
                f"(no real orders were placed)."
            )
            return

        for idx, order in enumerate(filled_orders):
            try:
                # Reverse order: BUY becomes SELL, SELL becomes BUY
                reverse_side: Literal["BUY", "SELL"] = (
                    "SELL" if order.side == "BUY" else "BUY"
                )

                logger.warning(
                    f"Execution {execution_id}: Rolling back leg {idx} - "
                    f"Placing {reverse_side} {order.filled_qty} {order.symbol}"
                )

                reverse_order = Order(
                    symbol=order.symbol,
                    side=reverse_side,
                    qty=order.filled_qty,
                    order_type="market",
                    market=order.market,
                )

                placed_order = await self.client.place_order(reverse_order)
                if not placed_order.order_id:
                    logger.error(
                        f"Execution {execution_id}: Rollback leg {idx} FAILED - "
                        f"place_order returned no order_id for {order.symbol}"
                    )
                    continue
                filled_order = await self._poll_order_status(
                    placed_order.order_id, placed_order.symbol
                )

                if filled_order.status not in ("FILLED", "PARTIALLY_FILLED"):
                    logger.error(
                        f"Execution {execution_id}: Rollback leg {idx} FAILED - "
                        "Order status="
                        f"{filled_order.status}, filled={filled_order.filled_qty}. "
                        "Manual intervention may be required."
                    )
                elif filled_order.filled_qty < order.filled_qty:
                    logger.warning(
                        f"Execution {execution_id}: Rollback leg {idx} PARTIAL - "
                        "Expected "
                        f"{order.filled_qty}, filled {filled_order.filled_qty}. "
                        "Residual position may remain on exchange."
                    )
                else:
                    logger.info(f"Execution {execution_id}: Rollback leg {idx} SUCCESS")

            except Exception as e:
                logger.error(
                    f"Execution {execution_id}: Rollback leg {idx} FAILED - {str(e)}. "
                    f"Manual intervention may be required."
                )

    async def _poll_order_status(
        self,
        order_id: str,
        symbol: str,
        order_time_ms: Optional[int] = None,
    ) -> Order:
        """Poll order status until filled or timeout.

        Args:
            order_id: Order ID to track
            symbol: Trading symbol
            order_time_ms: Optional order submission time in ms. If
                provided, fetch_order can recover the real fill price
                from userTrades when the order response has
                avgPrice=0 with filled_qty>0.

        Returns:
            Order with updated status, filled_amount, average_price, commission
        """
        start_time = time.time()
        poll_interval = self.config.poll_interval_ms / 1000.0  # Convert to seconds

        while time.time() - start_time < self.config.order_timeout_seconds:
            await asyncio.sleep(poll_interval)

            # Fetch order status from Binance API
            order = await self.client.fetch_order(
                symbol, order_id, order_time_ms=order_time_ms
            )

            if order.status in ["PARTIALLY_FILLED", "NEW"]:
                # Continue polling for partial fills
                logger.debug(f"Order {order_id} partially filled: {order.filled_qty}")
                continue
            else:
                return order

        return order

    async def _fetch_symbol_precision(self, symbol: str) -> None:
        """Fetch and cache symbol precision info from exchange."""
        symbol_info = await self.client.get_symbol_info(symbol=symbol)
        self._symbol_info_cache[symbol] = symbol_info

    async def _calibrate_order(
        self,
        order: Order,
        expected_price: Optional[float] = None,
    ) -> Order:
        """Calibrate order to meet Binance precision requirements.

        Adjusts qty to LOT_SIZE step_size, price to quote precision, and
        bumps qty for market orders to satisfy MIN_NOTIONAL when needed.

        Args:
            order: Order with qty and price to calibrate
            expected_price: Reference price for notional checks. Required
                when the exchange's MIN_NOTIONAL filter would otherwise be
                violated. The trade leg's expected price is the natural
                source.

        Returns:
            Order with calibrated qty and price
        """
        from decimal import ROUND_DOWN, ROUND_UP, Decimal

        # Get symbol info
        symbol_info = self._symbol_info_cache.get(order.symbol)
        if not symbol_info:
            await self._fetch_symbol_precision(order.symbol)
            symbol_info = self._symbol_info_cache.get(order.symbol)

        if not symbol_info:
            return order

        # Calibrate quantity to step_size
        if order.qty and order.qty > 0:
            lot_size = symbol_info.lot_size_filter
            decimal_qty = Decimal(str(order.qty))
            decimal_step = Decimal(str(lot_size.step_size))

            # Round down to step_size
            calibrated_qty_dec = (decimal_qty // decimal_step) * decimal_step

            # Enforce MIN_NOTIONAL for market orders: bump qty up so that
            # qty * price >= min_notional. Testnet minimum is 5 USDT; live
            # may differ. min_notional == 0 means "not set" → skip the check.
            notional_filter = symbol_info.notional_filter
            if (
                notional_filter is not None
                and notional_filter.min_notional > 0
                and notional_filter.apply_to_market
                and order.order_type == "market"
                and expected_price is not None
                and expected_price > 0
            ):
                decimal_price = Decimal(str(expected_price))
                decimal_min_notional = Decimal(str(notional_filter.min_notional))
                current_notional = calibrated_qty_dec * decimal_price
                if current_notional < decimal_min_notional:
                    bumped = (
                        decimal_min_notional / decimal_price / decimal_step
                    ).quantize(Decimal("1"), rounding=ROUND_UP) * decimal_step
                    bumped_float = float(bumped)
                    if bumped_float > lot_size.max_qty:
                        logger.warning(
                            f"{order.symbol}: MIN_NOTIONAL bump would "
                            f"require qty={bumped_float} which exceeds "
                            f"max_qty={lot_size.max_qty}; clamping"
                        )
                        calibrated_qty_dec = Decimal(str(lot_size.max_qty))
                    else:
                        calibrated_qty_dec = bumped

            # Clamp to min/max bounds
            calibrated_qty = max(
                lot_size.min_qty,
                min(float(calibrated_qty_dec), lot_size.max_qty),
            )
            order.qty = calibrated_qty

        # Calibrate price (limit orders only)
        if order.order_type == "limit" and order.price and float(order.price) > 0:
            price_filter = symbol_info.price_filter
            decimal_price = Decimal(str(order.price))
            decimal_tick = Decimal(str(price_filter.tick_size))

            # Round to nearest tick size
            # Store as string to preserve trailing zeros (e.g., "232.20" not 232.2)
            calibrated_price = (decimal_price / decimal_tick).quantize(
                Decimal("1"), rounding=ROUND_DOWN
            ) * decimal_tick
            order.price = str(calibrated_price)

        return order
