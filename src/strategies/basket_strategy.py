"""Basket cointegration strategy (ADR-016).

The N-asset generalization of the pair strategy: Johansen cointegration
on triples (k=3), one cointegrating vector ``w`` per basket, live spread
= ``w · log(current_prices)`` z-scored against discovery-time mean/std.

Key differences from the old PCA-on-returns ``MultivariantStrategy``
(per ADR-016):

- **Price-level spread** (not returns) → no return-horizon mismatch.
- **One spread per basket** (not per-PC z-scores) → no n_components
  crash, no profit/entry/exit component inconsistency.
- **Correct commission** = ``2 × rate × Σ|w_i|`` (not a magic number).
- **No ``asyncio.sleep`` on the hot path.**
- **``on_tick`` does not swallow exceptions silently** (the root cause
  that hid the old ``AttributeError``s — per AGENTS.md anti-pattern).
- **``ratio``-weighted leg sizing** (ADR-016 D4) via ``TradeManager``.
"""

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
    Set,
    Tuple,
    cast,
)
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from src.basket_discovery.models import DiscoveredBasket
from src.domain import (
    INVALIDATING_CLOSE_REASONS,
    Position,
    Signal,
    TickData,
    TradeLeg,
)
from src.position_manager import BasePositionManager
from src.strategies.base_strategy import (
    _PAUSE_LABELS,
    BaseStrategy,
    PauseLevel,
)
from src.strategies.basket_manager import BasketManager, BasketState
from src.streams.consumer import BaseConsumer
from src.streams.listeners import (
    BasketDiscoveryListener,
    BasketInvalidateListener,
    PositionCloseListener,
    StreamKey,
    SymbolUntradeableListener,
    parse_tick_data,
)
from src.streams.publisher import BasePublisher
from src.utils.logging import logger


class BasketStrategyConfig(BaseModel):
    """Live trading config for BasketStrategy (ADR-016)."""

    zscore_entry: float = 2.0
    zscore_exit: float = 0.5
    basket_capital_usd: float = 1000.0
    max_positions: int = 1
    max_positions_per_basket: int = 1
    commission_rate: float = 0.0005
    min_profit_margin_pct: float = 0.001
    log_interval: float = 5.0

    # Backoff to prevent rapid re-entries after closing a position
    backoff_entry_sec: float = 60.0

    # ADR-018 D4: per-position risk thresholds derived from spread variance
    stop_loss_spread_multiplier: float = 3.0
    half_life_multiplier: float = 5.0


class BasketStrategy(
    BaseStrategy,
    PositionCloseListener,
    BasketDiscoveryListener,
    BasketInvalidateListener,
    SymbolUntradeableListener,
):
    """Statistical arbitrage strategy for cointegrated asset baskets.

    Trades the spread ``w · log(prices)`` where ``w`` is the Johansen
    cointegrating vector discovered by :class:`BasketDiscoveryJob`.
    Entry when ``|z| > zscore_entry``; exit when ``|z| < zscore_exit``.
    """

    strategy_name = "basket_strategy"

    def __init__(
        self,
        config: BasketStrategyConfig,
        position_manager: BasePositionManager,
        publisher: Optional[BasePublisher] = None,
        consumer: Optional[BaseConsumer] = None,
        db_pool: Optional[Any] = None,
        strategy_name: Optional[str] = None,
    ):
        super().__init__(strategy_name=strategy_name)

        self.config = config
        self.zscore_entry = config.zscore_entry
        self.zscore_exit = config.zscore_exit
        self.basket_capital_usd = config.basket_capital_usd
        self.max_positions = config.max_positions
        self.max_positions_per_basket = config.max_positions_per_basket
        self.commission_rate = config.commission_rate
        self.min_profit_margin_pct = config.min_profit_margin_pct

        self.position_manager = position_manager
        self.publisher = publisher
        self.consumer = consumer
        self._db_pool = db_pool
        self.is_listening = False

        # Pause level state is inherited from BaseStrategy (ADR-014 D1).

        # Basket lifecycle is delegated to BasketManager.
        self.basket_manager = BasketManager(
            strategy_name=self.strategy_name,
            position_manager=position_manager,
            db_pool=db_pool,
            log_interval=config.log_interval,
        )

        # Latest price per symbol (the most recent tick). The basket
        # spread reads ``w · log(current_prices)`` directly (ADR-016);
        # no candle aggregation, EMA, or lookback window is needed on
        # this path (those live on the trend strategy's
        # ``PriceTracker``). ``None`` until the first tick lands.
        self.prices: Dict[str, Optional[float]] = {}

        # Per-symbol last tick tracking for status queries.
        self._last_tick_per_symbol: Dict[str, datetime] = {}

        # Periodic expired-basket cleanup (avoids DB query on every tick).
        self._cleanup_interval_sec: float = 60.0
        self._last_cleanup_time: float = 0.0

        logger.info(
            f"BasketStrategy initialized: "
            f"z_entry={self.zscore_entry}, z_exit={self.zscore_exit}, "
            f"basket_capital={self.basket_capital_usd}USD, "
            f"max_positions={self.max_positions}"
        )

    def validate_signal(self, signal: Signal) -> bool:
        return True

    @property
    def symbols(self) -> Set[str]:
        """Return all symbols present in active baskets."""
        return self.basket_manager.symbols

    @property
    def baskets(self) -> List[DiscoveredBasket]:
        """Return current active baskets."""
        return self.basket_manager.baskets

    @property
    def _baskets(self) -> Dict[Tuple[str, ...], BasketState]:
        """Backward-compat access to the internal basket map.

        Prefer using :meth:`basket_manager` methods over reaching into this
        dict; exposed primarily for tests and legacy callers.
        """
        return self.basket_manager._baskets

    @_baskets.setter
    def _baskets(self, value: Dict[Tuple[str, ...], BasketState]) -> None:
        """Allow tests to inject basket state directly."""
        self.basket_manager._baskets = value

    # ========================================================================
    # Lifecycle
    # ========================================================================

    def start_listening(self) -> None:
        """Start listening for tick data from consumer.

        Per ADR-014 D1: ``start_listening`` resets the pause level to
        ``PauseLevel.NONE`` ("start" means "full operation"). The
        reset is inherited from ``BaseStrategy.start_listening``.
        """
        # BaseStrategy resets pause_level to NONE.
        super().start_listening()

        if not self.consumer:
            logger.error("Consumer not configured; cannot start listening.")
            return

        # Bootstrap baskets from DB + active positions before starting.
        # Only run when the in-memory set is empty so that baskets added
        # via events before start_listening() are not cleared.
        async def _bootstrap() -> None:
            logger.info(
                f"BasketStrategy '{self.strategy_name}' bootstrapping baskets from DB"
            )
            await self.basket_manager.bootstrap()
            self._sync_symbol_callbacks()
            sym_str = (
                sorted(self.basket_manager.symbols)
                if self.basket_manager.symbols
                else "none"
            )
            logger.info(
                f"BasketStrategy '{self.strategy_name}' bootstrap complete: "
                f"baskets={len(self.basket_manager.baskets)} "
                f"symbols={sym_str}"
            )

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(_bootstrap())
        except RuntimeError:
            logger.warning("No event loop running; skipping basket load")

        logger.info(
            f"BasketStrategy '{self.strategy_name}' starting to listen for tick data; "
            f"is_listening={self.is_listening}"
        )
        self.is_listening = True
        self.consumer.start()

    def stop_listening(self) -> None:
        """Stop listening for tick data."""
        self.is_listening = False
        if self.consumer:
            self.consumer.stop()
            logger.info("BasketStrategy stopped listening for tick data")

    @property
    def db_pool(self) -> Optional[Any]:
        """Return the DB pool and keep the basket manager in sync."""
        return self._db_pool

    @db_pool.setter
    def db_pool(self, value: Optional[Any]) -> None:
        """Update both the strategy and the basket manager DB pool references."""
        self._db_pool = value
        self.basket_manager.db_pool = value

    def _sync_symbol_callbacks(self) -> None:
        """Sync price trackers and tick callbacks with current symbols."""
        target = self.symbols
        current = set(self.prices.keys())

        logger.info(
            f"BasketStrategy '{self.strategy_name}' _sync_symbol_callbacks: "
            f"current={sorted(current) if current else 'none'} "
            f"target={sorted(target) if target else 'none'}"
        )

        for symbol in target - current:
            self._register_symbol(symbol)

        for symbol in current - target:
            self._unregister_symbol(symbol)

    def _register_symbol(self, symbol: str) -> None:
        """Register a tick callback for a symbol.

        The price itself is stored in ``self.prices`` on the first tick;
        nothing to preload (no candle history). ``Runner.start_strategy``
        skips the OHLCV fetch for ``BasketStrategy`` accordingly.
        """
        if symbol in self.prices:
            return
        self.prices[symbol] = None
        if self.consumer:
            self.consumer.register_callback(
                StreamKey.market_data(symbol),
                cast(Callable[[Any], Awaitable[None]], self.on_tick),
                parser=parse_tick_data,
            )
        logger.info(f"Added tick callback for {symbol}")

    def _unregister_symbol(self, symbol: str) -> None:
        """Drop the stored price and unregister the tick callback.

        Passes the callback to ``unregister_callback`` so
        ``BaseConsumer`` can match and remove the exact ``on_tick``
        entry (the callback is a required positional arg; omitting it
        raised ``TypeError`` on every symbol drop).
        """
        if symbol in self.prices:
            self.prices.pop(symbol, None)
        if self.consumer:
            self.consumer.unregister_callback(
                StreamKey.market_data(symbol),
                cast(Callable[[Any], Awaitable[None]], self.on_tick),
            )
        logger.info(f"Removed tick callback for {symbol}")

    # ========================================================================
    # Event handlers (listener mixins)
    # ========================================================================

    async def on_discovered_baskets(self, event: dict) -> None:
        """Handle basket update events from BasketDiscoveryJob.

        The strategy is the owner of the ``discovered_baskets`` table
        (ADR-009 D2 mirrored for baskets): it persists the incoming
        discovery results and then updates its in-memory state.
        """
        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            logger.debug(
                f"BasketStrategy '{self.strategy_name}' ignoring basket update "
                f"for strategy '{strategy_name}'"
            )
            return

        raw_baskets = event.get("baskets", [])
        logger.info(
            f"BasketStrategy '{self.strategy_name}' received basket update: "
            f"{len(raw_baskets)} raw basket(s)"
        )
        discovered = [DiscoveredBasket.from_dict(b) for b in raw_baskets]
        if not discovered:
            logger.info(
                f"BasketStrategy '{self.strategy_name}' no baskets in update"
            )
            return

        await self.basket_manager.register_discovered_baskets(discovered)
        self._sync_symbol_callbacks()

    async def on_baskets_invalidated(self, event: dict) -> None:
        """Handle operator-driven basket invalidations (ADR-013 D3 mirrored)."""
        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            return

        invalidated = event.get("invalidated_baskets", []) or []
        if not invalidated:
            return

        await self.basket_manager.invalidate_baskets([tuple(a) for a in invalidated])
        self._sync_symbol_callbacks()

    async def on_position_closed(self, position: Position) -> None:
        """Cleanup after a position closes.

        If the Risk Manager closed the position because the stop-loss or
        max-holding-period was breached, the basket is soft-expired so no
        new positions can be opened on it. Existing positions on the same
        basket continue to close normally. Otherwise the basket remains
        active and may be re-entered by the strategy's normal entry logic.

        The trading lock that the Risk Manager published when triggering the
        close is released here after the basket has been invalidated and
        cleaned up, so new OPEN signals for this strategy are no longer
        blocked.
        """
        reason = position.metadata.get("reason")
        triggered_by = position.metadata.get("triggered_by")
        risk_close = (
            triggered_by == "risk_manager"
            and reason in INVALIDATING_CLOSE_REASONS
        )
        if risk_close:
            assets = position.metadata.get("basket_assets")
            if assets:
                await self.basket_manager.expire_basket(tuple(assets))

        await self.basket_manager.cleanup()
        self._sync_symbol_callbacks()

        if risk_close:
            await self._publish_trading_unlock()

    async def _publish_trading_unlock(self) -> None:
        """Publish a trading:unlock event for this strategy.

        Called after a risk-manager-driven close has been fully processed
        and the basket has been invalidated. Releasing the lock allows the
        TradeManager to accept new OPEN signals for this strategy again.
        """
        if not self.publisher:
            return
        await self.publisher.publish(
            StreamKey.TRADING_UNLOCK,
            {"data": json.dumps({"strategy": self.strategy_name})},
        )
        logger.info(f"Published trading:unlock for {self.strategy_name}")

    async def on_symbols_untradeable(self, symbols: Set[str]) -> None:
        """Handle symbols that failed to open a position."""
        await self.basket_manager.invalidate_baskets_for_symbols(symbols)
        self._sync_symbol_callbacks()

    # ------------------------------------------------------------------
    # Periodic cleanup (throttled, fire-and-forget when possible)
    # ------------------------------------------------------------------

    async def _maybe_cleanup(self) -> None:
        """Run expired-basket cleanup if enough time has elapsed."""
        now = time.time()
        if now - self._last_cleanup_time < self._cleanup_interval_sec:
            return
        self._last_cleanup_time = now

        async def _cleanup_baskets() -> None:
            await self.basket_manager.cleanup()

        try:
            asyncio.create_task(_cleanup_baskets())
        except RuntimeError:
            await _cleanup_baskets()

    # ========================================================================
    # Tick Processing (hot path)
    # ========================================================================

    async def on_tick(self, tick: TickData) -> None:
        """Handle incoming tick data and react immediately.

        Unlike the old MultivariantStrategy, this does NOT swallow
        exceptions silently (per AGENTS.md anti-pattern: "Catching
        exceptions broadly in execution without logging and re-raising").
        """
        try:
            if tick.symbol not in self.prices:
                self._log_throttled(
                    "market", f"Skipping tick for {tick.symbol}: not in prices"
                )
                return

            # Track last tick time per symbol for status queries
            self._last_tick_per_symbol[tick.symbol] = datetime.now(timezone.utc)

            # Periodic background cleanup of expired baskets (throttled).
            await self._maybe_cleanup()

            self.prices[tick.symbol] = float(tick.price)

            # Process all baskets that contain this symbol
            for basket in self.basket_manager.baskets:
                if tick.symbol in basket.assets:
                    if self._has_sufficient_data(basket.assets):
                        await self.process_basket(basket)
                    else:
                        self._log_throttled(
                            "market",
                            f"Skipping basket {basket.assets} due to insufficient data",
                        )
        except Exception as e:
            logger.error(
                f"Error processing tick for {tick.symbol}: {e}",
                exc_info=True,
            )
            raise

    async def process(self) -> Optional[Signal]:
        """Process all active baskets (used by the simulation runner)."""
        for basket in self.basket_manager.baskets:
            if self._has_sufficient_data(basket.assets):
                await self.process_basket(basket)
        return None

    async def process_basket(self, basket: DiscoveredBasket) -> None:
        """Process a single basket: compute spread, manage positions.

        Gated by :attr:`pause_level` (ADR-014 D2):

        - ``PauseLevel.ENTRIES_AND_EXITS`` → short-circuit at the top;
          the spread analysis, position-manager DB query, and both
          decision paths are skipped. ``on_tick`` keeps updating
          ``self.prices`` so the next resume is warm.
        - ``PauseLevel.ENTRIES`` → run exits (close existing
          positions), skip entries.
        - ``PauseLevel.NONE`` → run both (default).

        The risk manager is unaffected: it runs on its own consumer
        subscription and can still publish ``FORCE_CLOSE`` signals
        for SL / TP / timeout in all pause levels.
        """
        # ADR-014 D2: passive mode short-circuit. Skip the expensive
        # spread analysis + position-manager DB call + both decision
        # paths. on_tick still feeds self.prices.
        if self.pause_level == PauseLevel.ENTRIES_AND_EXITS:
            self._log_throttled(
                "entry_eval",
                f"Skipping basket {basket.assets} due to "
                f"pause_level={self.pause_level}",
            )
            return

        try:
            # Step 1: Get current prices for all assets
            prices = self._get_current_prices(basket.assets)
            log_prices = np.log(prices)

            # Step 2: Compute spread = w · log(prices) (price-level, NOT returns)
            w = np.array(basket.cointegrating_vector)
            spread = float(w @ log_prices)

            # Step 3: Z-score against discovery-time mean/std
            if basket.spread_std <= 0:
                self._log_throttled(
                    "entry_eval",
                    f"Skipping basket {basket.assets} due to non-positive "
                    f"spread_std={basket.spread_std}",
                )
                return
            z = (spread - basket.spread_mean) / basket.spread_std

            # Step 4: Manage exits (close existing positions if z reverted)
            # ADR-014 D2: skip if exits_paused. The risk manager is
            # unaffected and can still FORCE_CLOSE on SL/TP/timeout.
            active_positions = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            if not self._exits_paused:
                await self._manage_exits(z, basket, active_positions)

            # Step 5: Manage entries (open new positions if z is extreme)
            # ADR-014 D2: skip if entries_paused.
            if not self._entries_paused:
                if len(active_positions) >= self.max_positions:
                    self._log_throttled(
                        "entry_eval",
                        f"Entry skip: {len(active_positions)} active "
                        f">= max_positions={self.max_positions} (global)",
                    )
                    return
                n_active = len(
                    [
                        p
                        for p in active_positions
                        if p.metadata.get("basket_assets") == list(basket.assets)
                    ]
                )
                await self._manage_entries(z, basket, prices, n_active)

        except Exception as e:
            logger.error(
                f"Error in process_basket for {basket.assets}: {e}",
                exc_info=True,
            )
            raise

    # ========================================================================
    # Price Data Access
    # ========================================================================

    def _has_sufficient_data(self, assets: Tuple[str, ...]) -> bool:
        """Check that every asset has a current price.

        The spread reads the last tick per asset, so "sufficient" is
        simply "we've seen at least one tick for each leg" — no candle
        lookback window is required (ADR-016 spread uses
        ``w · log(current_prices)``, z-scored against discovery-time
        ``spread_mean`` / ``spread_std``).
        """
        for asset in assets:
            price = self.prices.get(asset)
            if price is None:
                return False
        return True

    def _get_current_prices(self, assets: Tuple[str, ...]) -> np.ndarray:
        """Get current prices for all assets in basket order."""
        prices = []
        for asset in assets:
            price = self.prices[asset]
            if price is None or price <= 0:
                raise ValueError(f"Invalid price for {asset}: {price}")
            prices.append(price)
        return np.array(prices)

    # ========================================================================
    # Entry Logic
    # ========================================================================

    async def _manage_entries(
        self,
        z: float,
        basket: DiscoveredBasket,
        prices: np.ndarray,
        n_active: int,
    ) -> None:
        """Evaluate and potentially open a new basket position."""
        if abs(z) <= self.zscore_entry:
            self._log_throttled(
                "entry_eval",
                f"Entry skip: z={z:.4f} within entry threshold "
                f"[-{self.zscore_entry}, {self.zscore_entry}]",
            )
            return

        if n_active >= self.max_positions_per_basket:
            self._log_throttled(
                "entry_eval",
                f"Entry skip: {n_active} active on {basket.assets} "
                f">= max_positions_per_basket={self.max_positions_per_basket}",
            )
            return

        # Backoff: avoid re-entering the same basket too soon after closing
        since_entry = self.basket_manager.seconds_since_entry(basket.assets)
        if since_entry < self.config.backoff_entry_sec:
            self._log_throttled(
                "entry_eval",
                f"Entry skip: {since_entry:.0f}s since last entry on "
                f"{basket.assets} < backoff_entry_sec={self.config.backoff_entry_sec}",
            )
            return

        # Profitability check (commission + margin)
        if not self._is_profitable(z, basket):
            self._log_throttled(
                "entry_eval",
                f"Entry eval: z={z:.4f}, "
                f"expected profit below commission + margin — skipping",
            )
            return

        await self._open_position(z, basket, prices)

    def _is_profitable(self, z: float, basket: DiscoveredBasket) -> bool:
        """Check if expected profit exceeds commission + margin."""
        z_change = abs(z) - self.zscore_exit
        expected_spread_change = z_change * basket.spread_std

        w = np.array(basket.cointegrating_vector)
        total_abs_w = float(np.sum(np.abs(w)))
        expected_profit_pct = (
            expected_spread_change / total_abs_w if total_abs_w > 0 else 0.0
        )

        total_commission_pct = 2 * self.commission_rate
        min_required = total_commission_pct + self.min_profit_margin_pct

        profitable = expected_profit_pct > min_required

        self._log_throttled(
            "entry_eval",
            f"Entry eval: z={z:.4f}, exp_profit={expected_profit_pct * 100:.4f}%, "
            f"min_req={min_required * 100:.4f}%, profitable={profitable}",
        )

        return profitable

    async def _open_position(
        self,
        z: float,
        basket: DiscoveredBasket,
        prices: np.ndarray,
    ) -> None:
        """Open a basket position with N legs from the cointegrating vector."""
        w = np.array(basket.cointegrating_vector)

        # Direction: positive z → spread too high → short the spread
        direction = -1 if z > 0 else 1

        # Uniform sizing contract: ratio = budget fraction (sums to 1).
        # The cointegrating vector w gives relative log-price exposure;
        # budget fractions ∝ |w_i| / Σ|w_j|.
        total_abs_w = float(np.sum(np.abs(w)))

        legs: List[TradeLeg] = []
        for i, asset in enumerate(basket.assets):
            weight = abs(w[i])
            if weight < 1e-6:
                continue

            legs.append(
                TradeLeg(
                    symbol=asset,
                    side="BUY" if (direction * w[i] > 0) else "SELL",
                    ratio=weight / total_abs_w,
                    price=float(prices[i]),
                )
            )

        if not legs:
            logger.warning(f"No valid legs for basket {basket.assets}; skipping")
            return

        # ADR-018 D4: compute per-position risk thresholds from discovery spread_std
        stop_loss_pct = (
            self.config.stop_loss_spread_multiplier * basket.spread_std / total_abs_w
            if total_abs_w > 0
            else None
        )
        max_holding_period = int(
            basket.half_life_hours * self.config.half_life_multiplier * 3600
        )

        signal = Signal(
            id=str(uuid4()),
            strategy=self.strategy_name,
            signal_type="OPEN",
            legs=legs,
            confidence=min(1.0, abs(z) / (2.0 * self.zscore_entry)),
            metadata={
                "reason": "COINTEGRATION_MEAN_REVERSION",
                "basket_assets": list(basket.assets),
                "cointegrating_vector": list(w),
                "z_score_at_entry": z,
                "spread_mean": basket.spread_mean,
                "spread_std": basket.spread_std,
                "position_budget_usd": self.basket_capital_usd,
                "n_legs": len(legs),
                "stop_loss_pct": stop_loss_pct,
                "max_holding_period": max_holding_period,
            },
        )

        if self.publisher:
            await self.publisher.publish(
                f"signals:{self.strategy_name}",
                {"data": signal.model_dump_json()},
            )

        self.basket_manager.record_entry(basket.assets)

        logger.info(
            f"Opened basket position {signal.id}: {len(legs)} legs, "
            f"assets={basket.assets}, z={z:.4f}, "
            f"confidence={signal.confidence:.2f}"
        )

    # ========================================================================
    # Exit Logic
    # ========================================================================

    async def _manage_exits(
        self,
        z: float,
        basket: DiscoveredBasket,
        active_positions: List[Position],
    ) -> None:
        """Evaluate and potentially close existing basket positions."""
        for position in active_positions:
            pos_assets = position.metadata.get("basket_assets")
            if pos_assets != list(basket.assets):
                continue

            if abs(z) < self.zscore_exit:
                await self._close_position(position, "MEAN_REVERSION")

    async def _close_position(
        self,
        position: Position,
        reason: str = "UNKNOWN",
    ) -> None:
        """Close an existing basket position."""
        legs = [
            TradeLeg(
                id=leg.id,
                symbol=leg.symbol,
                side="SELL" if leg.side == "LONG" else "BUY",
                quantity=leg.quantity,
                price=leg.current_price or leg.entry_price,
            )
            for leg in position.legs
        ]

        signal = Signal(
            id=position.id,
            strategy=self.strategy_name,
            signal_type="CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={
                "reason": reason,
            },
        )

        if self.publisher:
            await self.publisher.publish(
                f"signals:{self.strategy_name}",
                {"data": signal.model_dump_json()},
            )

        logger.info(
            f"Closed basket position {position.id}: "
            f"{len(position.legs)} legs, reason={reason}"
        )

    # ========================================================================
    # Metrics & Utilities
    # ========================================================================

    def get_metrics(self) -> Dict:
        """Get strategy state and metrics.

        Emits the pause-level state (``pause_level`` / ``pause_label``
        / ``entries_paused`` / ``exits_paused``) and
        ``last_tick_per_symbol`` so the shared operator status view
        (``_format_strategy_status``) renders the correct pause level
        and last-tick times for baskets. Without these keys a basket
        that is paused at ENTRIES / ENTRIES_AND_EXITS still renders as
        "Pause level: Full".
        """
        # Per-symbol last tick times (ISO format, or None if no tick yet)
        last_tick_per_symbol = {
            asset: (
                self._last_tick_per_symbol[asset].isoformat()
                if asset in self._last_tick_per_symbol
                else None
            )
            for asset in self.prices
        }

        metrics = self.basket_manager.get_metrics()
        metrics.update(
            {
                "strategy": self.strategy_name,
                "is_listening": self.is_listening,
                "pause_level": self.pause_level.value,
                "pause_label": _PAUSE_LABELS[self.pause_level],
                "entries_paused": self._entries_paused,
                "exits_paused": self._exits_paused,
                # Override manager's list-form metrics with the scalar/format
                # that downstream callers (Telegram status view) expect.
                "active_baskets": len(self.basket_manager._baskets),
                "basket_assets": [list(a) for a in self.basket_manager._baskets],
                "last_tick_per_symbol": last_tick_per_symbol,
            }
        )
        return metrics

    def _log_throttled(self, key: str, message: str) -> None:
        """Log message if enough time has passed."""
        if self.basket_manager.should_log(key):
            logger.info(message)
            self.basket_manager.record_log(key)
