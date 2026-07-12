"""Basket cointegration strategy as a long-lived :class:`Service` (ADR-016/017).

The N-asset generalization of the pair strategy: Johansen cointegration
on triples (k=3), one cointegrating vector ``w`` per basket, live spread
= ``w · log(current_prices)`` z-scored against discovery-time mean/std.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import uuid4

import numpy as np
from pydantic import BaseModel

from src.basket_discovery.job import BasketDiscoveryJob
from src.basket_discovery.models import BasketDiscoveryConfig, DiscoveredBasket
from src.domain import (
    INVALIDATING_CLOSE_REASONS,
    Position,
    Signal,
    TickData,
    TradeLeg,
)
from src.infra.exchange import BinanceClient
from src.position_manager import BasePositionManager
from src.services.scheduler_service import SchedulerService
from src.services.event_bus import EventType, get_bus
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.service import RedisEventBusService
from src.services.service import Service
from src.strategies.base_strategy import (
    _PAUSE_LABELS,
    BaseStrategy,
    PauseLevel,
)
from src.strategies.basket_manager import BasketManager, BasketState
from src.streams.listeners import parse_json_data, parse_position, parse_tick_data
from src.utils.logging import logger

_DEFAULT_FALLBACK_SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "ADAUSDT",
    "DOGEUSDT",
    "DOTUSDT",
]


class BasketStrategyConfig(BaseModel):
    """Live trading config for basket strategy (ADR-016)."""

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


class BasketStrategyService(Service, BaseStrategy):
    """Statistical arbitrage strategy for cointegrated asset baskets.

    Trades the spread ``w · log(prices)`` where ``w`` is the Johansen
    cointegrating vector discovered by :class:`BasketDiscoveryJob`.
    Entry when ``|z| > zscore_entry``; exit when ``|z| < zscore_exit``.

    Strategies do not auto-start at boot — the operator arms them via
    :meth:`arm_and_start` (Runner / Telegram).
    """

    strategy_name = "basket_strategy"

    def __init__(
        self,
        strategy_name: str,
        config: BasketStrategyConfig,
        *,
        position_manager: BasePositionManager,
        event_bus_service: RedisEventBusService,
        db_pool: Any,
        exchange_client: BinanceClient,
        process_pool: Any,
        scheduler: SchedulerService,
        discovery_config: BasketDiscoveryConfig,
        fallback_symbols: list[str] | None = None,
    ) -> None:
        Service.__init__(
            self,
            service_id=strategy_name,
            name=f"Basket Strategy ({strategy_name})",
        )
        BaseStrategy.__init__(self, strategy_name=strategy_name)
        self.depends_on(event_bus_service)

        self.config = config
        self.zscore_entry = config.zscore_entry
        self.zscore_exit = config.zscore_exit
        self.basket_capital_usd = config.basket_capital_usd
        self.max_positions = config.max_positions
        self.max_positions_per_basket = config.max_positions_per_basket
        self.commission_rate = config.commission_rate
        self.min_profit_margin_pct = config.min_profit_margin_pct

        self.position_manager = position_manager
        self._event_bus_service = event_bus_service
        self._listeners: list[Listener] = []
        self._db_pool = db_pool
        self.is_listening = False

        self._armed = False
        self._scheduler = scheduler

        self.basket_manager = BasketManager(
            strategy_name=self.strategy_name,
            position_manager=position_manager,
            db_pool=db_pool,
            log_interval=config.log_interval,
        )

        self.prices: Dict[str, Optional[float]] = {}
        self._last_tick_per_symbol: Dict[str, datetime] = {}
        self._cleanup_interval_sec: float = 60.0
        self._last_cleanup_time: float = 0.0

        self._discovery_job = BasketDiscoveryJob(
            strategy_name=strategy_name,
            exchange_client=exchange_client,
            db_pool=db_pool,
            process_pool=process_pool,
            fallback_symbols=fallback_symbols or _DEFAULT_FALLBACK_SYMBOLS,
            discovery_config=discovery_config,
            position_manager=position_manager,
        )
        scheduler.register(self._discovery_job)

        logger.info(
            f"BasketStrategyService initialized: {strategy_name} "
            f"z_entry={self.zscore_entry}, z_exit={self.zscore_exit}, "
            f"basket_capital={self.basket_capital_usd}USD, "
            f"max_positions={self.max_positions}"
        )

    @property
    def discovery_job(self) -> BasketDiscoveryJob:
        """The paired basket discovery job for this instance."""
        return self._discovery_job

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
        """Backward-compat access to the internal basket map."""
        return self.basket_manager._baskets

    @_baskets.setter
    def _baskets(self, value: Dict[Tuple[str, ...], BasketState]) -> None:
        """Allow tests to inject basket state directly."""
        self.basket_manager._baskets = value

    # ========================================================================
    # Service lifecycle
    # ========================================================================

    async def should_start(self) -> bool:
        return self._armed

    async def on_start(self) -> None:
        super().start_listening()
        await self._bootstrap_baskets()
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.MARKET_TICK,
                self._on_market_tick_event,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.BASKETS_UPDATED,
                self._on_baskets_updated_event,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.BASKETS_INVALIDATE,
                self._on_baskets_invalidate_event,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.POSITION_CLOSED,
                self._on_position_closed_event,
            )
        )
        self._listeners.append(
            self._event_bus_service.add_listener(
                self.name,
                EventType.SYMBOLS_UNTRADEABLE,
                self._on_symbols_untradeable_event,
            )
        )
        self.is_listening = True
        self.enable_discovery()
        self._mark_running()

    async def on_stop(self) -> None:
        self.is_listening = False
        for listener in list(self._listeners):
            self._event_bus_service.remove_listener(listener)
        self._listeners.clear()
        self.disable_discovery()

    async def arm_and_start(self) -> None:
        """Start listening and enable the paired discovery job."""
        self._armed = True
        await self.start()

    async def disarm_and_stop(self) -> None:
        """Stop listening and disable the paired discovery job."""
        await self.stop()
        self._armed = False

    def enable_discovery(self) -> None:
        """Resume and immediately run the paired basket discovery job."""
        self._discovery_job.enabled = True
        self._scheduler.resume_job(self._discovery_job.job_id)
        self._scheduler.run_job_now(self._discovery_job.job_id)

    def disable_discovery(self) -> None:
        """Pause the paired basket discovery job."""
        self._discovery_job.enabled = False
        self._scheduler.pause_job(self._discovery_job.job_id)

    # ========================================================================
    # Strategy lifecycle
    # ========================================================================

    def start_listening(self) -> None:
        """Reset pause level; ticks arrive via the event bus."""
        super().start_listening()
        self.is_listening = True

    def stop_listening(self) -> None:
        """Stop reacting to market ticks."""
        self.is_listening = False
        logger.info("BasketStrategyService stopped listening for tick data")

    @property
    def db_pool(self) -> Optional[Any]:
        """Return the DB pool and keep the basket manager in sync."""
        return self._db_pool

    @db_pool.setter
    def db_pool(self, value: Optional[Any]) -> None:
        """Update both the strategy and the basket manager DB pool references."""
        self._db_pool = value
        self.basket_manager.db_pool = value

    async def _bootstrap_baskets(self) -> None:
        """Load baskets from DB and sync tracked symbols."""
        logger.info(
            f"BasketStrategyService '{self.strategy_name}' "
            f"bootstrapping baskets from DB"
        )
        await self.basket_manager.bootstrap()
        self._sync_symbol_callbacks()
        sym_str = (
            sorted(self.basket_manager.symbols)
            if self.basket_manager.symbols
            else "none"
        )
        logger.info(
            f"BasketStrategyService '{self.strategy_name}' bootstrap complete: "
            f"baskets={len(self.basket_manager.baskets)} "
            f"symbols={sym_str}"
        )

    def _sync_symbol_callbacks(self) -> None:
        """Sync price slots with current basket symbols."""
        target = self.symbols
        current = set(self.prices.keys())

        logger.info(
            f"BasketStrategyService '{self.strategy_name}' _sync_symbol_callbacks: "
            f"current={sorted(current) if current else 'none'} "
            f"target={sorted(target) if target else 'none'}"
        )

        for symbol in target - current:
            self._register_symbol(symbol)

        for symbol in current - target:
            self._unregister_symbol(symbol)

    def _register_symbol(self, symbol: str) -> None:
        """Track a symbol for incoming market ticks."""
        if symbol in self.prices:
            return
        self.prices[symbol] = None
        logger.info(f"Added tick slot for {symbol}")

    def _unregister_symbol(self, symbol: str) -> None:
        """Drop the stored price for a symbol."""
        if symbol in self.prices:
            self.prices.pop(symbol, None)
        logger.info(f"Removed tick slot for {symbol}")

    # ========================================================================
    # Event bus handlers
    # ========================================================================

    async def _on_market_tick_event(self, payload: dict) -> None:
        if not self.is_listening:
            return
        tick = parse_tick_data(payload)
        if tick.symbol in self.prices:
            await self.on_tick(tick)

    async def _on_baskets_updated_event(self, payload: dict) -> None:
        event = (
            parse_json_data(payload) if "data" in payload else payload
        )
        await self.on_discovered_baskets(event)

    async def _on_baskets_invalidate_event(self, payload: dict) -> None:
        event = (
            parse_json_data(payload) if "data" in payload else payload
        )
        await self.on_baskets_invalidated(event)

    async def _on_position_closed_event(self, payload: dict) -> None:
        strategy_type = payload.get("strategy_type")
        if strategy_type and strategy_type != self.strategy_name:
            return
        position = parse_position(payload)
        await self.on_position_closed(position)

    async def _on_symbols_untradeable_event(self, payload: dict) -> None:
        symbols = set(payload.get("symbols", []))
        if symbols:
            await self.on_symbols_untradeable(symbols)

    async def on_discovered_baskets(self, event: dict) -> None:
        """Handle basket update events from BasketDiscoveryJob."""
        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            logger.debug(
                f"BasketStrategyService '{self.strategy_name}' ignoring basket update "
                f"for strategy '{strategy_name}'"
            )
            return

        raw_baskets = event.get("baskets", [])
        logger.info(
            f"BasketStrategyService '{self.strategy_name}' received basket update: "
            f"{len(raw_baskets)} raw basket(s)"
        )
        discovered = [DiscoveredBasket.from_dict(b) for b in raw_baskets]
        if not discovered:
            logger.info(
                f"BasketStrategyService '{self.strategy_name}' no baskets in update"
            )
            return

        await self.basket_manager.register_discovered_baskets(discovered)
        self._sync_symbol_callbacks()

    async def on_baskets_invalidated(self, event: dict) -> None:
        """Handle operator-driven basket invalidations."""
        strategy_name = event.get("strategy_name")
        if strategy_name and strategy_name != self.strategy_name:
            return

        invalidated = event.get("invalidated_baskets", []) or []
        if not invalidated:
            return

        await self.basket_manager.invalidate_baskets([tuple(a) for a in invalidated])
        self._sync_symbol_callbacks()

    async def on_position_closed(self, position: Position) -> None:
        """Cleanup after a position closes."""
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
        """Publish a trading unlock event for this strategy."""
        await get_bus().publish(
            EventType.TRADING_UNLOCK,
            {"strategy": self.strategy_name},
        )
        logger.info(f"Published trading:unlock for {self.strategy_name}")

    async def on_symbols_untradeable(self, symbols: Set[str]) -> None:
        """Handle symbols that failed to open a position."""
        await self.basket_manager.invalidate_baskets_for_symbols(symbols)
        self._sync_symbol_callbacks()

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
        """Handle incoming tick data and react immediately."""
        try:
            if tick.symbol not in self.prices:
                self._log_throttled(
                    "market", f"Skipping tick for {tick.symbol}: not in prices"
                )
                return

            self._last_tick_per_symbol[tick.symbol] = datetime.now(timezone.utc)
            await self._maybe_cleanup()
            self.prices[tick.symbol] = float(tick.price)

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
        """Process a single basket: compute spread, manage positions."""
        if self.pause_level == PauseLevel.ENTRIES_AND_EXITS:
            self._log_throttled(
                "entry_eval",
                f"Skipping basket {basket.assets} due to "
                f"pause_level={self.pause_level}",
            )
            return

        try:
            prices = self._get_current_prices(basket.assets)
            log_prices = np.log(prices)

            w = np.array(basket.cointegrating_vector)
            spread = float(w @ log_prices)

            if basket.spread_std <= 0:
                self._log_throttled(
                    "entry_eval",
                    f"Skipping basket {basket.assets} due to non-positive "
                    f"spread_std={basket.spread_std}",
                )
                return
            z = (spread - basket.spread_mean) / basket.spread_std

            active_positions = await self.position_manager.get_active_positions(
                strategy_type=self.strategy_name
            )
            if not self._exits_paused:
                await self._manage_exits(z, basket, active_positions)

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

    def _has_sufficient_data(self, assets: Tuple[str, ...]) -> bool:
        """Check that every asset has a current price."""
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

        since_entry = self.basket_manager.seconds_since_entry(basket.assets)
        if since_entry < self.config.backoff_entry_sec:
            self._log_throttled(
                "entry_eval",
                f"Entry skip: {since_entry:.0f}s since last entry on "
                f"{basket.assets} < backoff_entry_sec={self.config.backoff_entry_sec}",
            )
            return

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
        direction = -1 if z > 0 else 1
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

        await get_bus().publish(
            EventType.TRADE_SIGNAL,
            {"data": signal.model_dump_json()},
        )

        self.basket_manager.record_entry(basket.assets)

        logger.info(
            f"Opened basket position {signal.id}: {len(legs)} legs, "
            f"assets={basket.assets}, z={z:.4f}, "
            f"confidence={signal.confidence:.2f}"
        )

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

        await get_bus().publish(
            EventType.TRADE_SIGNAL,
            {"data": signal.model_dump_json()},
        )

        logger.info(
            f"Closed basket position {position.id}: "
            f"{len(position.legs)} legs, reason={reason}"
        )

    def get_metrics(self) -> Dict:
        """Get strategy state and metrics."""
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


__all__ = ["BasketStrategyConfig", "BasketStrategyService"]
