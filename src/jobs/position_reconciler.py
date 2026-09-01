"""Position reconciler job: config, pure compare, scheduled tick.

Detects and alerts on divergence between PostgreSQL open positions
(:class:`~src.data_operations.positions.PositionCRUD`) and Binance
Futures. Detect + alert only (ADR-004) — never mutates DB or exchange
state. Comparison is per-symbol net (ADR-010).

Dry-run skips ticks via :meth:`PositionReconcilerJob.should_run`.
"""

from __future__ import annotations

import asyncio
import time
from enum import Enum
from typing import Dict, Iterable, List, Optional, Tuple

from pydantic import BaseModel, Field

from src.data_operations.positions import PositionCRUD
from src.domain import AccountInfo, Position, PositionInfo
from src.infra.exchange.base import BaseExchangeClient, ExchangeClientError
from src.infra.exchange.binance_client import BinanceClientError
from src.jobs.base import BaseJob
from src.utils.alerts import publish_alert
from src.utils.logging import logger

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class PositionReconcilerConfig(BaseModel):
    """Tunables for :class:`PositionReconcilerJob`.

    Attributes:
        interval_sec: Scheduler interval. Default 300 s (5 min).
        quantity_tolerance_pct: Relative qty tolerance (fraction).
            Absolute threshold is
            ``max(|db| * quantity_tolerance_pct, min_step_qty)``.
        alert_cooldown_sec: Suppress duplicate alerts for the same
            ``(type, symbol, side)`` within this window.
    """

    interval_sec: int = Field(default=300, ge=1)
    quantity_tolerance_pct: float = Field(default=0.001, ge=0.0, lt=1.0)
    alert_cooldown_sec: int = Field(default=300, ge=0)


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class DiscrepancyType(str, Enum):
    """Kinds of divergence between DB and exchange position sets."""

    MISMATCH = "mismatch"
    MISSING_ON_EXCHANGE = "missing_on_exchange"
    ORPHAN_ON_EXCHANGE = "orphan_on_exchange"


class Discrepancy(BaseModel):
    """A single divergence between DB and exchange position sets."""

    type: DiscrepancyType
    symbol: str
    side: str
    db_qty: float
    exchange_qty: float


class ReconciliationReport(BaseModel):
    """Result of comparing DB positions against exchange positions."""

    checked: int = 0
    discrepancies: List[Discrepancy] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Pure engine (no I/O)
# ---------------------------------------------------------------------------


def _signed_leg_qty(side: str, qty: float) -> float:
    """Apply the sign convention: LONG = +, SHORT = -."""
    if side == "LONG":
        return float(qty)
    if side == "SHORT":
        return -float(qty)
    raise ValueError(f"Unexpected leg side: {side!r}")


def _aggregate_db_positions(
    positions: Iterable[Position],
) -> Dict[str, float]:
    """Collapse DB ``Position.legs`` to ``symbol -> net signed qty``."""
    out: Dict[str, float] = {}
    for position in positions:
        for leg in position.legs:
            if leg.status == "CLOSED":
                continue
            signed = _signed_leg_qty(leg.side, leg.quantity)
            out[leg.symbol] = out.get(leg.symbol, 0.0) + signed
    return {symbol: qty for symbol, qty in out.items() if qty != 0.0}


def _signed_exchange_qty(pos: PositionInfo) -> float:
    """Resolve a Binance ``PositionInfo`` to a signed quantity."""
    amt = float(pos.position_amt)
    if amt == 0.0:
        return 0.0
    if pos.position_side == "BOTH":
        return amt
    if pos.position_side == "LONG":
        return amt
    if pos.position_side == "SHORT":
        return -amt
    raise ValueError(f"Unexpected position_side: {pos.position_side!r}")


def _aggregate_exchange_positions(
    positions: Iterable[PositionInfo],
) -> Dict[str, float]:
    """Collapse Binance ``PositionInfo`` to ``symbol -> net signed qty``."""
    out: Dict[str, float] = {}
    for pos in positions:
        signed = _signed_exchange_qty(pos)
        if signed == 0.0:
            continue
        out[pos.symbol] = out.get(pos.symbol, 0.0) + signed
    return out


def _tolerance_threshold(
    db_qty: float,
    tolerance_pct: float,
    min_step_qty: float,
) -> float:
    """Allowed absolute difference between DB and exchange qty."""
    return max(abs(db_qty) * tolerance_pct, min_step_qty)


def _side_from_signed(qty: float) -> str:
    """Map a signed qty to ``LONG`` or ``SHORT``."""
    return "LONG" if qty > 0 else "SHORT"


def reconcile(
    db_positions: List[Position],
    exchange_positions: List[PositionInfo],
    *,
    tolerance_pct: float = 0.001,
    min_step_qty: float = 0.0,
) -> ReconciliationReport:
    """Compare DB positions against Binance positions per-symbol net.

    Pure function: same inputs → same output, no side effects.
    """
    db = _aggregate_db_positions(db_positions or [])
    ex = _aggregate_exchange_positions(exchange_positions or [])

    keys = set(db) | set(ex)
    discrepancies: List[Discrepancy] = []
    for symbol in keys:
        db_qty_signed = db.get(symbol, 0.0)
        ex_qty_signed = ex.get(symbol, 0.0)
        db_abs = abs(db_qty_signed)
        ex_abs = abs(ex_qty_signed)
        if symbol in db and symbol not in ex:
            discrepancies.append(
                Discrepancy(
                    type=DiscrepancyType.MISSING_ON_EXCHANGE,
                    symbol=symbol,
                    side=_side_from_signed(db_qty_signed),
                    db_qty=db_abs,
                    exchange_qty=0.0,
                )
            )
        elif symbol not in db and symbol in ex:
            discrepancies.append(
                Discrepancy(
                    type=DiscrepancyType.ORPHAN_ON_EXCHANGE,
                    symbol=symbol,
                    side=_side_from_signed(ex_qty_signed),
                    db_qty=0.0,
                    exchange_qty=ex_abs,
                )
            )
        else:
            threshold = _tolerance_threshold(
                db_qty_signed, tolerance_pct, min_step_qty
            )
            if abs(db_qty_signed - ex_qty_signed) > threshold:
                discrepancies.append(
                    Discrepancy(
                        type=DiscrepancyType.MISMATCH,
                        symbol=symbol,
                        side=_side_from_signed(db_qty_signed),
                        db_qty=db_abs,
                        exchange_qty=ex_abs,
                    )
                )

    return ReconciliationReport(checked=len(keys), discrepancies=discrepancies)


# ---------------------------------------------------------------------------
# Scheduled job
# ---------------------------------------------------------------------------

_DISC_TYPE_LABEL = {
    DiscrepancyType.MISMATCH: "mismatch",
    DiscrepancyType.MISSING_ON_EXCHANGE: "missing_on_exchange",
    DiscrepancyType.ORPHAN_ON_EXCHANGE: "orphan_on_exchange",
}


class PositionReconcilerJob(BaseJob):
    """Async reconciler tick; ``BaseJob`` per ADR-008.

    ``run()`` is the scheduler entry point. ``check()`` is a thin alias
    for older call sites. Concurrent invocations are coalesced via an
    :class:`asyncio.Lock` (second caller is a no-op).
    """

    @property
    def job_id(self) -> str:
        return "position_reconciler"

    def __init__(
        self,
        position_crud: PositionCRUD,
        exchange_client: BaseExchangeClient,
        config: PositionReconcilerConfig,
        *,
        dry_run: bool = False,
    ) -> None:
        super().__init__()
        self._position_crud = position_crud
        self._exchange_client = exchange_client
        self._config = config
        self._dry_run = dry_run
        self._lock = asyncio.Lock()
        self._last_alert_ts: Dict[Tuple[str, str, str], float] = {}

    @property
    def interval_sec(self) -> float:
        return self._config.interval_sec

    @property
    def config(self) -> PositionReconcilerConfig:
        return self._config

    @property
    def position_crud(self) -> PositionCRUD:
        return self._position_crud

    async def should_run(self) -> bool:
        """Skip ticks in dry-run; otherwise always run."""
        return not self._dry_run

    async def run(self) -> Optional[ReconciliationReport]:
        """Run a single reconciliation tick (the ``BaseJob`` contract)."""
        if self._lock.locked():
            logger.debug(
                "PositionReconcilerJob.run: tick already in flight; skipping"
            )
            return None

        async with self._lock:
            try:
                db_positions = await self._position_crud.get_all_active_positions()
                account = await self._exchange_client.account_info()
                exchange_positions = self._extract_exchange_positions(account)
            except (ExchangeClientError, BinanceClientError, asyncio.TimeoutError) as e:
                logger.warning(f"PositionReconcilerJob transient error: {e}")
                return None
            except Exception as e:  # noqa: BLE001
                logger.error(
                    f"PositionReconcilerJob unexpected error: {e}",
                    exc_info=True,
                )
                return None

            report = reconcile(
                db_positions,
                exchange_positions,
                tolerance_pct=self._config.quantity_tolerance_pct,
                min_step_qty=0.0,
            )

        if report.discrepancies:
            await self._maybe_alert(report)

        return report

    async def check(self) -> Optional[ReconciliationReport]:
        """Backward-compat alias for :meth:`run`."""
        return await self.run()

    @staticmethod
    def _extract_exchange_positions(
        account: AccountInfo,
    ) -> List[PositionInfo]:
        """Pull the non-flat position list from an ``AccountInfo``."""
        if not account.positions:
            return []
        return [p for p in account.positions if p.position_amt != 0]

    async def _maybe_alert(self, report: ReconciliationReport) -> None:
        """Send at most one Telegram message per tick, deduped by signature."""
        now = time.time()
        cooldown = self._config.alert_cooldown_sec
        creditable: List[Discrepancy] = []
        for d in report.discrepancies:
            key = (_DISC_TYPE_LABEL[d.type], d.symbol, d.side)
            last = self._last_alert_ts.get(key, 0.0)
            if now - last >= cooldown:
                creditable.append(d)

        if not creditable:
            logger.debug(
                "PositionReconcilerJob: all discrepancies within cooldown; "
                "suppressing alert"
            )
            return

        try:
            await publish_alert(
                self._format_alert_message(report),
                level="warning",
            )
        except Exception:  # noqa: BLE001
            logger.debug(
                "PositionReconcilerJob: alert publish failed; "
                "cooldown still credited so we don't spam"
            )
        for d in creditable:
            key = (_DISC_TYPE_LABEL[d.type], d.symbol, d.side)
            self._last_alert_ts[key] = now

    def _format_alert_message(self, report: ReconciliationReport) -> str:
        """Render a single Telegram message describing the discrepancies."""
        lines = [
            "Position reconciliation found discrepancies:",
            f"checked: {report.checked}",
        ]
        for d in report.discrepancies:
            lines.append(
                f"  - [{_DISC_TYPE_LABEL[d.type]}] {d.symbol} {d.side}: "
                f"db={d.db_qty} exchange={d.exchange_qty}"
            )
        return "\n".join(lines)


__all__ = [
    "Discrepancy",
    "DiscrepancyType",
    "PositionReconcilerConfig",
    "PositionReconcilerJob",
    "ReconciliationReport",
    "reconcile",
]
