"""Position monitoring as a long-lived :class:`Service`."""

from __future__ import annotations

from datetime import UTC, datetime, timezone
from typing import Dict, List, Literal, Optional, Set

from pydantic import BaseModel

from src.data_operations.pnl import calculate_leg_pnl
from src.data_operations.positions import PositionCRUD
from src.domain import (
    Position,
    PositionCloseReason,
    PositionLeg,
    Signal,
    TickData,
    TradeLeg,
)
from src.services.event_bus import EventType, get_bus
from src.services.event_bus.in_memory import Listener
from src.services.event_bus.market_symbols import publish_market_symbols_updated
from src.services.event_bus.payloads import parse_tick_data
from src.services.event_bus.service import RedisEventBusService
from src.services.service import Service, make_service_state
from src.strategies.continuous_strategy import TickListener
from src.strategies.price_tracker import PriceTracker, PriceTrackerConfig
from src.utils.logging import logger

SERVICE_ID = "position_monitor"

MonitorState = make_service_state(
    "MonitorState",
    "RUNNING_STANDBY",
    "RUNNING_MONITORING",
    running=None,
)

_MONITOR_STATE_LABELS: dict[str, str] = {
    MonitorState.RUNNING_STANDBY.name: "Standby",
    MonitorState.RUNNING_MONITORING.name: "Monitoring",
}


def monitor_state_label(state: str) -> str:
    """Human-readable label for a position-monitor lifecycle state."""
    return _MONITOR_STATE_LABELS.get(state, state.replace("_", " ").title())


class PositionMonitorConfig(BaseModel):
    stop_loss_pct: float = 0.02
    trailing_stop_pct: float = 0.01
    trailing_stop_activation_pct: float = 0.005
    take_profit_pct: Optional[float] = None
    take_profit_usd: Optional[float] = None
    max_position_loss_usd: Optional[float] = None
    sync_interval_ms: int = 1000
    max_holding_period: Optional[int] = 86400
    max_holding_period_enabled: bool = True
    # Close a still-green position that never hit TP / mean-reversion exit.
    # ``None`` disables. Requires unrealized PnL above ``min_profitable_pnl_usd``.
    max_profitable_holding_period: Optional[int] = None
    max_profitable_holding_period_enabled: bool = True
    min_profitable_pnl_usd: float = 2.0
    enabled: bool = True
    stop_loss_mode: Literal["fixed", "trailing"] = "trailing"
    stream_prefix: str = "market_data"
    symbols: List[str] = ["BTCUSDT"]
    lookback_period: int = 100
    ema_period: int = 1
    price_tracker: PriceTrackerConfig = PriceTrackerConfig()
    # Used by the tick-PnL recompute (live PnL the monitor owns).
    commission_rate: float = 0.0005


class PositionMonitorService(Service, TickListener):
    """Monitors open positions and emits FORCE_CLOSE signals on risk breaches.

    While active, the service is in one of two running states:

    - ``RUNNING_STANDBY`` — listening for position lifecycle events, no open
      positions to monitor.
    - ``RUNNING_MONITORING`` — subscribed to market ticks and evaluating risk
      for open positions.
    """

    State = MonitorState
    _running_states = frozenset(
        {
            MonitorState.RUNNING_STANDBY,
            MonitorState.RUNNING_MONITORING,
        }
    )

    def __init__(
        self,
        config: PositionMonitorConfig,
        *,
        position_crud: PositionCRUD,
        event_bus_service: RedisEventBusService,
    ) -> None:
        super().__init__(service_id=SERVICE_ID, name="Position Monitor")
        self.depends_on(event_bus_service)
        self.config = config
        self.position_crud = position_crud
        self._event_bus_service = event_bus_service
        self._listeners: list[Listener] = []
        self._market_tick_listener: Listener | None = None

        self.price_trackers: Dict[str, PriceTracker] = {
            symbol: PriceTracker(config.price_tracker) for symbol in config.symbols
        }

        self._current_prices: Dict[str, float] = {}
        self._symbols: Set[str] = set()
        self._position_risk_state: Dict[str, Dict] = {}
        self._leg_risk_state: Dict[str, Dict] = {}
        self._last_tick_per_symbol: Dict[str, datetime] = {}

        logger.info(
            f"PositionMonitorService initialized: stop_loss={config.stop_loss_pct}%, "
            f"mode={config.stop_loss_mode}, enabled={config.enabled}"
        )

    @property
    def symbols(self) -> Set[str]:
        """Return symbols with active price trackers."""
        return set(self.price_trackers.keys())

    @property
    def is_monitoring(self) -> bool:
        """``True`` when actively evaluating open-position risk from ticks."""
        return self._state == self.State.RUNNING_MONITORING

    async def should_start(self) -> bool:
        if not self.config.enabled:
            logger.info("PositionMonitorService disabled in config, not starting")
            return False
        return True

    async def on_start(self) -> None:
        for event_type in (EventType.POSITION_OPENED, EventType.POSITION_CLOSED):
            self._listeners.append(
                self._event_bus_service.add_listener(
                    self.name,
                    event_type,
                    self._on_position_lifecycle_event,
                )
            )
        await self.refresh_from_open_positions()
        if not self.is_monitoring:
            self._mark_running_standby()
        logger.info("PositionMonitorService started")

    async def on_stop(self) -> None:
        await self._end_monitoring()
        for listener in list(self._listeners):
            self._event_bus_service.remove_listener(listener)
        self._listeners.clear()
        self._market_tick_listener = None
        logger.info("PositionMonitorService stopped")

    async def _on_position_lifecycle_event(self, payload: dict) -> None:
        await self.refresh_from_open_positions()

    async def refresh_from_open_positions(self) -> None:
        """Sync monitor mode and symbols to the current open-position universe."""
        if not self.config.enabled:
            logger.debug("Position monitor disabled; skipping refresh")
            return

        has_open = await self.position_crud.has_active_positions()
        if not has_open:
            if self.is_monitoring:
                logger.info("No open positions; entering standby")
                await self._end_monitoring()
            else:
                await self._publish_market_symbols(symbols=set())
            return

        symbols = await self.position_crud.get_active_symbols()
        if not self.is_monitoring:
            logger.info(
                "Open positions detected; entering monitoring mode "
                f"for symbols={sorted(symbols)}"
            )
            await self._begin_monitoring(symbols)
            return

        self.sync_symbols(symbols)
        await self.prune_stale_position_state()
        await self._publish_market_symbols(symbols=set(symbols))
        logger.debug(
            "PositionMonitorService refreshed: symbols={}",
            sorted(symbols),
        )

    async def _begin_monitoring(self, symbols: List[str]) -> None:
        if self._market_tick_listener is None:
            self._market_tick_listener = self._event_bus_service.add_listener(
                self.name,
                EventType.MARKET_TICK,
                self._on_market_tick_event,
            )
            self._listeners.append(self._market_tick_listener)

        self.sync_symbols(symbols)
        await self.prune_stale_position_state()
        await self._publish_market_symbols(symbols=set(symbols))
        self._mark_running_monitoring()
        logger.info("PositionMonitorService monitoring open positions")

    async def _end_monitoring(self) -> None:
        if not self.is_monitoring and self._market_tick_listener is None:
            return

        await self._publish_market_symbols(symbols=set())
        if self._market_tick_listener is not None:
            self._event_bus_service.remove_listener(self._market_tick_listener)
            self._listeners.remove(self._market_tick_listener)
            self._market_tick_listener = None
        self.sync_symbols([])
        if self.is_running:
            self._mark_running_standby()
        logger.info("PositionMonitorService left monitoring mode")

    def _mark_running_standby(self) -> None:
        self._state = self.State.RUNNING_STANDBY
        if self._started_at is None:
            self._started_at = datetime.now(UTC)

    def _mark_running_monitoring(self) -> None:
        self._state = self.State.RUNNING_MONITORING
        if self._started_at is None:
            self._started_at = datetime.now(UTC)

    def add_symbols(self, symbols: List[str]) -> None:
        """Add symbols — creates price trackers."""
        new_symbols = [s for s in symbols if s not in self.config.symbols]
        if not new_symbols:
            return

        for symbol in new_symbols:
            if symbol not in self.price_trackers:
                self.price_trackers[symbol] = PriceTracker(self.config.price_tracker)
            self._symbols.add(symbol)
            logger.info(f"PositionMonitorService added symbol: {symbol}")

        self.config.symbols = list(set(self.config.symbols) | set(new_symbols))

    def remove_symbols(self, symbols: List[str]) -> None:
        """Remove symbols — cleans up state."""
        obsolete = [s for s in symbols if s in self.config.symbols]
        if not obsolete:
            return

        for symbol in obsolete:
            self._symbols.discard(symbol)
            self.price_trackers.pop(symbol, None)
            self._current_prices.pop(symbol, None)
            legs_to_remove = [
                leg_id
                for leg_id, state in self._leg_risk_state.items()
                if state.get("symbol") == symbol
            ]
            for leg_id in legs_to_remove:
                self._leg_risk_state.pop(leg_id, None)
            logger.info(f"PositionMonitorService removed symbol: {symbol}")

        self.config.symbols = [s for s in self.config.symbols if s not in obsolete]

    def sync_symbols(self, symbols: List[str]) -> None:
        """Align tracked symbols with the current open-position universe."""
        desired = set(symbols)
        current = set(self.price_trackers.keys())
        to_add = sorted(desired - current)
        to_remove = sorted(current - desired)
        if to_add:
            self.add_symbols(to_add)
        if to_remove:
            self.remove_symbols(to_remove)

    async def _publish_market_symbols(self, *, symbols: set[str] | None = None) -> None:
        """Publish open-position symbol demand for the market collector."""
        if symbols is None:
            symbols = set(await self.position_crud.get_active_symbols())
        await publish_market_symbols_updated(
            self._event_bus_service,
            source=self.service_id,
            symbols=symbols,
        )
        logger.info(
            "PositionMonitorService published market symbol demand: "
            f"{sorted(symbols) if symbols else 'none'}"
        )

    async def prune_stale_position_state(self) -> None:
        """Drop risk state for positions that are no longer open."""
        active_ids = {
            position.id
            for position in await self.position_crud.get_all_active_positions()
        }
        stale_ids = [
            position_id
            for position_id in self._position_risk_state
            if position_id not in active_ids
        ]
        for position_id in stale_ids:
            self._position_risk_state.pop(position_id, None)

    async def _refresh_live_pnl_for_symbol(
        self, symbol: str, current_price: float
    ) -> None:
        """Recompute live PnL for open positions touching *symbol* and persist it.

        The monitor is the only component that has both the open positions
        and the current tick price, so it owns the live-PnL refresh: read
        open positions for the symbol, recompute leg PnL via the pure
        :func:`calculate_leg_pnl`, and write the result to the Redis live
        layer through :meth:`PositionCRUD.store_pnl`.
        """
        positions = await self.position_crud.get_active_positions(symbol=symbol)
        for position in positions:
            if position.status != "OPEN":
                continue
            for leg in position.legs:
                if leg.symbol == symbol and leg.status == "OPEN":
                    calculate_leg_pnl(
                        leg,
                        current_price=current_price,
                        commission_rate=self.config.commission_rate,
                    )
            position.total_unrealized_pnl = sum(
                leg.unrealized_pnl for leg in position.legs
            )
            position.total_expected_pnl = sum(leg.expected_pnl for leg in position.legs)
            await self.position_crud.store_pnl(position)

    async def _on_market_tick_event(self, payload: dict) -> None:
        await self.on_tick(parse_tick_data(payload))

    async def on_tick(self, tick: TickData) -> None:
        """Handle incoming tick data."""
        if not self.config.enabled or not self.is_monitoring:
            return

        self._last_tick_per_symbol[tick.symbol] = datetime.now(timezone.utc)
        self._current_prices[tick.symbol] = tick.price

        await self._refresh_live_pnl_for_symbol(tick.symbol, tick.price)

        tracker = self.price_trackers.get(tick.symbol)
        if not tracker:
            self.price_trackers[tick.symbol] = PriceTracker(self.config.price_tracker)
            tracker = self.price_trackers[tick.symbol]
            logger.info(
                f"PositionMonitorService lazily created tracker for {tick.symbol}"
            )

        candle = tracker.add_tick(tick)
        if candle:
            await self._check_positions_for_symbol(tick.symbol, tick.price)

    def _initialize_position_risk_state(self, position: Position) -> None:
        if position.id not in self._position_risk_state:
            self._position_risk_state[position.id] = {
                "best_combined_pnl_pct": 0.0,
                "is_closing": False,
                "initial_unrealized_pnl": 0.0,
            }
            logger.info(
                f"Initialized position-level risk tracking for {position.id}: "
                f"strategy={position.strategy_type}, legs={len(position.legs)}"
            )

    def _initialize_leg_risk_state(self, leg: PositionLeg) -> None:
        if leg.id not in self._leg_risk_state:
            self._leg_risk_state[leg.id] = {
                "best_price": leg.entry_price,
                "is_closing": False,
            }
            logger.debug(
                f"Initialized leg-level tracking for {leg.symbol}: "
                f"entry={leg.entry_price:.4f}, side={leg.side}"
            )

    async def _check_positions_for_symbol(
        self, symbol: str, current_price: float
    ) -> None:
        active_positions = await self.position_crud.get_active_positions(symbol=symbol)

        for position in active_positions:
            self._initialize_position_risk_state(position)
            if self._position_risk_state[position.id].get("is_closing"):
                continue

            has_symbol = any(leg.symbol == symbol for leg in position.legs)
            if not has_symbol:
                continue

            for leg in position.legs:
                self._initialize_leg_risk_state(leg)

            combined_pnl_pct = position.unrealized_pnl_pct
            combined_pnl_usd = position.total_unrealized_pnl
            risk_state = self._position_risk_state[position.id]

            if combined_pnl_pct > risk_state["best_combined_pnl_pct"]:
                risk_state["best_combined_pnl_pct"] = combined_pnl_pct
                logger.debug(
                    f"Position {position.id} best PnL updated: {combined_pnl_pct:.2f}%"
                )

            if (
                self.config.stop_loss_mode == "trailing"
                and self._is_trailing_stop_hit(position, combined_pnl_pct)
                and combined_pnl_usd > 2
            ):
                await self._trigger_close(
                    position, reason=PositionCloseReason.TRAILING_STOP_HIT
                )
                continue

            per_position_sl = self._resolve_stop_loss_pct(position)
            max_holding_period = self._resolve_max_holding_period(position)

            if (
                self.config.max_holding_period_enabled
                and max_holding_period is not None
            ):
                holding_period = (
                    datetime.now(timezone.utc) - position.entry_time
                ).total_seconds()
                if holding_period > max_holding_period:
                    await self._trigger_close(
                        position, reason=PositionCloseReason.HOLDING_PERIOD_EXCEEDED
                    )
                    continue

            stop_loss_hit = self._is_combined_stop_loss_hit(
                combined_pnl_pct=combined_pnl_pct,
                combined_pnl_usd=combined_pnl_usd,
                stop_loss_pct=per_position_sl,
                max_position_loss_usd=self.config.max_position_loss_usd,
            )
            if stop_loss_hit:
                await self._trigger_close(
                    position, reason=PositionCloseReason.STOP_LOSS_HIT
                )
                continue

            if (
                self.config.take_profit_pct is not None
                or self.config.take_profit_usd is not None
            ):
                take_profit_hit = self._is_combined_take_profit_hit(
                    combined_pnl_pct=combined_pnl_pct,
                    combined_pnl_usd=combined_pnl_usd,
                    take_profit_pct=self.config.take_profit_pct,
                    take_profit_usd=self.config.take_profit_usd,
                )
                if take_profit_hit:
                    await self._trigger_close(
                        position, reason=PositionCloseReason.TAKE_PROFIT_HIT
                    )
                    continue

            if self._is_profitable_holding_exceeded(
                position, combined_pnl_usd=combined_pnl_usd
            ):
                await self._trigger_close(
                    position,
                    reason=PositionCloseReason.PROFITABLE_HOLDING_EXCEEDED,
                )

    def _resolve_stop_loss_pct(self, position: Position) -> float:
        """Return the effective stop-loss fraction.

        Uses the tighter (minimum) of the strategy-stamped metadata value and
        the global monitor config. A wide basket stamp (3–7%) must not override
        a tighter operator cap.
        """
        stamped = position.metadata.get("stop_loss_pct")
        global_cap = self.config.stop_loss_pct
        if stamped is not None:
            return min(float(stamped), float(global_cap))
        return float(global_cap)

    def _resolve_max_holding_period(self, position: Position) -> Optional[float]:
        """Return the effective holding-period cap in seconds.

        Uses the tighter (minimum) of the strategy-stamped metadata value and
        the global monitor config when both are set. Falls back to whichever
        is present; ``None`` disables the check for this position.
        """
        stamped = position.metadata.get("max_holding_period")
        global_cap = self.config.max_holding_period
        if stamped is not None and global_cap is not None:
            return min(float(stamped), float(global_cap))
        if stamped is not None:
            return float(stamped)
        if global_cap is not None:
            return float(global_cap)
        return None

    def _is_profitable_holding_exceeded(
        self,
        position: Position,
        *,
        combined_pnl_usd: float,
    ) -> bool:
        """True when a still-green position has been open longer than the cap.

        Does not invalidate baskets and does not lock trading — it frees
        capital stuck in mild winners that never hit TP / mean reversion.
        """
        if not self.config.max_profitable_holding_period_enabled:
            return False
        cap = self.config.max_profitable_holding_period
        if cap is None:
            return False
        if combined_pnl_usd <= self.config.min_profitable_pnl_usd:
            return False
        holding_period = (
            datetime.now(timezone.utc) - position.entry_time
        ).total_seconds()
        if holding_period <= float(cap):
            return False
        logger.info(
            f"Position {position.id} profitable holding exceeded: "
            f"held={holding_period:.0f}s > cap={cap}s, "
            f"pnl_usd={combined_pnl_usd:.2f} "
            f"> min={self.config.min_profitable_pnl_usd:.2f}"
        )
        return True

    def _is_trailing_stop_hit(
        self,
        position: Position,
        current_combined_pnl_pct: float,
    ) -> bool:
        risk_state = self._position_risk_state[position.id]
        best_combined_pnl = risk_state["best_combined_pnl_pct"]

        if best_combined_pnl < self.config.trailing_stop_activation_pct:
            return False

        drawdown_pct = best_combined_pnl - current_combined_pnl_pct
        if drawdown_pct > 0:
            effective_stop_loss_pct = (
                self.config.trailing_stop_pct or self.config.stop_loss_pct
            )
            if drawdown_pct >= effective_stop_loss_pct:
                logger.info(
                    f"Position {position.id} trailing stop hit: "
                    f"best_pnl={best_combined_pnl:.4f}%, "
                    f"current={current_combined_pnl_pct:.4f}%, "
                    f"drawdown={drawdown_pct:.4f}% >= "
                    f"threshold={effective_stop_loss_pct:.4f}%"
                )
                return True
        return False

    def _calculate_combined_pnl(self, position: Position) -> tuple[float, float]:
        total_entry_value = sum(leg.entry_price * leg.quantity for leg in position.legs)
        pnl_usd = position.total_unrealized_pnl
        pnl_pct = pnl_usd / total_entry_value if total_entry_value > 0 else 0.0
        return pnl_pct, pnl_usd

    def _is_combined_stop_loss_hit(
        self,
        combined_pnl_pct: float,
        combined_pnl_usd: float,
        stop_loss_pct: float,
        max_position_loss_usd: Optional[float] = None,
    ) -> bool:
        if combined_pnl_pct <= -stop_loss_pct:
            return True
        if max_position_loss_usd and combined_pnl_usd <= -max_position_loss_usd:
            return True
        return False

    def _is_combined_take_profit_hit(
        self,
        combined_pnl_pct: float,
        combined_pnl_usd: float,
        take_profit_pct: Optional[float] = None,
        take_profit_usd: Optional[float] = None,
    ) -> bool:
        """Return True if either configured take-profit threshold is met.

        Mirrors stop-loss: ``take_profit_pct`` and ``take_profit_usd`` are
        independent and optional; either firing is enough to close.
        """
        if take_profit_pct is not None and combined_pnl_pct >= take_profit_pct:
            return True
        if take_profit_usd is not None and combined_pnl_usd >= take_profit_usd:
            return True
        return False

    async def _trigger_close(
        self,
        position: Position,
        reason: PositionCloseReason,
    ) -> None:
        logger.info(
            f"FORCE CLOSE TRIGGERED for position {position.id}: reason={reason}, "
            f"legs={len(position.legs)}"
        )

        if reason in {
            PositionCloseReason.STOP_LOSS_HIT,
            PositionCloseReason.HOLDING_PERIOD_EXCEEDED,
        }:
            await self._publish_trading_lock(position.strategy_type)

        legs = []
        for leg in position.legs:
            current_price = self._current_prices.get(leg.symbol, leg.entry_price)
            close_side: Literal["BUY", "SELL"] = "SELL" if leg.side == "LONG" else "BUY"
            close_leg = TradeLeg(
                id=leg.id,
                symbol=leg.symbol,
                side=close_side,
                quantity=leg.quantity,
                price=current_price,
            )
            legs.append(close_leg)

        signal = Signal(
            id=position.id,
            strategy=position.strategy_type,
            signal_type="FORCE_CLOSE",
            legs=legs,
            confidence=1.0,
            metadata={
                "reason": reason.value,
                "triggered_by": "position_monitor",
            },
        )
        await self._publish_signal(signal)

    def get_metrics(self) -> dict:
        tracked_symbols = list(self.price_trackers.keys())
        last_tick_per_symbol = {
            sym: (
                self._last_tick_per_symbol[sym].isoformat()
                if sym in self._last_tick_per_symbol
                else None
            )
            for sym in tracked_symbols
        }
        return {
            "state": self._state.name,
            "is_running": self.is_running,
            "monitoring": self.is_monitoring,
            "enabled": self.config.enabled,
            "symbols": tracked_symbols,
            "total_symbols": len(tracked_symbols),
            "stop_loss_mode": self.config.stop_loss_mode,
            "stop_loss_pct": self.config.stop_loss_pct,
            "trailing_stop_pct": self.config.trailing_stop_pct,
            "last_tick_per_symbol": last_tick_per_symbol,
            "price_tracker_buffer_sizes": {
                sym: tracker.get_buffer_size()
                for sym, tracker in self.price_trackers.items()
            },
        }

    async def _publish_trading_lock(self, strategy: str) -> None:
        await get_bus().publish(
            EventType.TRADING_LOCK,
            {"strategy": strategy},
        )
        logger.info(f"Published trading:lock for {strategy}")

    async def _publish_signal(self, signal: Signal) -> None:
        await get_bus().publish(
            EventType.TRADE_SIGNAL,
            {"data": signal.model_dump_json()},
        )
        logger.info(
            f"Published {signal.signal_type} signal {signal.id} "
            f"for {signal.strategy}"
        )


__all__ = [
    "SERVICE_ID",
    "MonitorState",
    "PositionMonitorConfig",
    "PositionMonitorService",
    "monitor_state_label",
]
