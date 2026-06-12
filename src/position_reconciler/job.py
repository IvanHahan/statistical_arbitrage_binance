"""Position reconciler job.

Pulls positions from ``BasePositionManager`` and Binance Futures, runs
the pure-function engine, records Prometheus metrics, and (on
discrepancies) sends a deduped Telegram alert.

This module is the **only** place in the reconciler that touches I/O —
the engine is a pure function and the scheduler is a thin APScheduler
wrapper. The job is also the only place that enforces the
[detect + alert only](../adrs/adr-004-position-reconciler-policy.md)
policy: nothing it does mutates state on the DB or the exchange.
"""

import asyncio
import time
from typing import Dict, List, Optional, Tuple

from src.domain import AccountInfo, PositionInfo
from src.infra.exchange.binance_client import BinanceClient, BinanceClientError
from src.monitoring.metrics import (
    position_reconciliation_discrepancies_total,
    position_reconciliation_duration_seconds,
    position_reconciliation_last_success_timestamp,
    position_reconciliation_runs_total,
)
from src.position_reconciler.config import PositionReconcilerConfig
from src.position_reconciler.engine import (
    Discrepancy,
    DiscrepancyType,
    reconcile,
)
from src.position_reconciler.models import ReconciliationReport
from src.position_manager.base import BasePositionManager
from src.portfolio_manager import PortfolioManager
from src.utils.logging import logger


_SENTINEL_TOLERANCE_PCT = 0.001
_DISC_TYPE_LABEL = {
    DiscrepancyType.MISMATCH: "mismatch",
    DiscrepancyType.MISSING_ON_EXCHANGE: "missing_on_exchange",
    DiscrepancyType.ORPHAN_ON_EXCHANGE: "orphan_on_exchange",
}


class PositionReconcilerJob:
    """Async reconciler tick.

    Lifecycle:
        job = PositionReconcilerJob(position_manager, exchange_client, config)
        await job.check()

    ``check()`` is the single entry point. It is safe to call from an
    APScheduler interval, a manual Telegram ``/reconcile`` command, or
    a unit test. Concurrent invocations are coalesced via an
    :class:`asyncio.Lock` (second caller is a no-op).
    """

    def __init__(
        self,
        position_manager: BasePositionManager,
        exchange_client: BinanceClient,
        config: PositionReconcilerConfig,
    ) -> None:
        self._position_manager = position_manager
        self._exchange_client = exchange_client
        self._config = config
        self._lock = asyncio.Lock()
        self._last_alert_ts: Dict[Tuple[str, str, str], float] = {}

        if isinstance(position_manager, PortfolioManager):
            raise TypeError(
                "PositionReconcilerJob must be injected with a "
                "BasePositionManager, not a PortfolioManager — see "
                "ADR-004 § Decision 2. PortfolioManager pulls live "
                "Binance state on every call and is the wrong "
                "read path for reconciliation."
            )

    @property
    def config(self) -> PositionReconcilerConfig:
        return self._config

    @property
    def position_manager(self) -> BasePositionManager:
        return self._position_manager

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def check(self) -> Optional[ReconciliationReport]:
        """Run a single reconciliation tick.

        Returns:
            The :class:`ReconciliationReport` on success, ``None`` on
            error or when another tick is already in flight.

        Side effects:
            - Updates 4 Prometheus metrics.
            - Sends at most one Telegram message per tick, only if
              the report has ≥ 1 discrepancy and at least one
              signature is outside the cooldown window.
        """
        if self._lock.locked():
            logger.debug(
                "PositionReconcilerJob.check: tick already in flight; skipping"
            )
            return None

        start = time.perf_counter()
        async with self._lock:
            try:
                db_positions = await self._position_manager.get_all_active_positions()
                account = await self._exchange_client.account_info()
                exchange_positions = self._extract_exchange_positions(account)
            except (BinanceClientError, asyncio.TimeoutError) as e:
                duration = time.perf_counter() - start
                logger.warning(f"PositionReconcilerJob transient error: {e}")
                self._record_metrics(error=True, duration_sec=duration, discrepancies=0)
                return None
            except Exception as e:  # noqa: BLE001
                duration = time.perf_counter() - start
                logger.error(
                    f"PositionReconcilerJob unexpected error: {e}", exc_info=True
                )
                self._record_metrics(error=True, duration_sec=duration, discrepancies=0)
                return None

            report = reconcile(
                db_positions,
                exchange_positions,
                tolerance_pct=self._config.quantity_tolerance_pct,
                min_step_qty=0.0,
            )

        duration = time.perf_counter() - start
        self._record_metrics(
            error=False,
            duration_sec=duration,
            discrepancies=len(report.discrepancies),
        )
        for d in report.discrepancies:
            position_reconciliation_discrepancies_total.labels(
                type=_DISC_TYPE_LABEL[d.type]
            ).inc()

        if report.discrepancies:
            await self._maybe_alert(report)

        return report

    # ------------------------------------------------------------------
    # I/O helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_exchange_positions(
        account: AccountInfo,
    ) -> List[PositionInfo]:
        """Pull the non-flat position list from an ``AccountInfo``.

        ``AccountInfo.positions`` is ``Optional``; absent or empty
        means nothing open on the exchange.
        """
        if not account.positions:
            return []
        return [p for p in account.positions if p.position_amt != 0]

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------

    def _record_metrics(
        self, *, error: bool, duration_sec: float, discrepancies: int
    ) -> None:
        if error:
            position_reconciliation_runs_total.labels(result="error").inc()
        elif discrepancies:
            position_reconciliation_runs_total.labels(result="discrepancies").inc()
        else:
            position_reconciliation_runs_total.labels(result="clean").inc()
            position_reconciliation_last_success_timestamp.set(time.time())
        position_reconciliation_duration_seconds.observe(duration_sec)

    # ------------------------------------------------------------------
    # Alerting
    # ------------------------------------------------------------------

    async def _maybe_alert(self, report: ReconciliationReport) -> None:
        """Send at most one Telegram message per tick, deduped by signature.

        A *signature* is ``(type, symbol, side)``. Within
        ``alert_cooldown_sec`` the same signature is suppressed. We
        always include all current discrepancies in the single message
        so the operator sees the full picture, but we only "credit"
        (timestamp) the signatures that are *not* in cooldown, so
        sustained divergence still re-alerts when the cooldown expires
        on the slowest signature.
        """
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
            await self._notify_telegram(self._format_alert_message(report))
        except Exception:  # noqa: BLE001
            logger.debug(
                "PositionReconcilerJob: Telegram send failed; "
                "cooldown still credited so we don't spam"
            )
        for d in creditable:
            key = (_DISC_TYPE_LABEL[d.type], d.symbol, d.side)
            self._last_alert_ts[key] = now

    def _format_alert_message(self, report: ReconciliationReport) -> str:
        """Render a single Telegram message describing the discrepancies.

        Format: one bullet per discrepancy, then a footer with the
        reconciliation timestamp. No emoji spam, no Markdown that
        Pyrogram's ``send_message`` will choke on.
        """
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

    @staticmethod
    async def _notify_telegram(msg: str) -> None:
        """Best-effort Telegram send; transport errors are swallowed.

        Mirrors ``pair_discovery.job._notify_telegram`` and
        ``trade_manager._notify_telegram``. We do not propagate
        exceptions because a failed alert must not fail the
        reconciliation tick.
        """
        try:
            from src.telegram_bot.bot import trading_bot

            await trading_bot.bot.send_message(
                chat_id=trading_bot.config.chat_id,
                text=msg,
            )
        except Exception:
            logger.debug("PositionReconcilerJob: Telegram notification failed")
