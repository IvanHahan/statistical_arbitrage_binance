"""Unit tests for ``PositionReconcilerJob``.

Covers:
- Pure happy paths: clean run, discrepancies run, no-side-effects on
  success.
- Metric surface: 4 metrics, correct labels, ``last_success_timestamp``
  only updated on clean runs.
- Alert path: one message per run, formatted correctly, swallowed
  Telegram transport errors, per-signature cooldown suppression and
  expiry.
- Error containment: ``BinanceClientError`` and arbitrary exceptions
  must not propagate; the run is counted as ``result="error"`` and no
  alert is sent.
- Re-entrancy: concurrent ``check()`` calls are coalesced.
- ADR-004 § Decision 2: ``__init__`` refuses a ``PortfolioManager`` to
  prevent silent regression of the read path.

The job's behaviour depends on ``reconcile`` (T-018a). The engine is
not patched here — we feed it real inputs (small DB + small exchange
slices) and assert on the side-effects (metrics + alert), not on the
report contents (those are engine's responsibility and already covered
in ``test_position_reconciler_engine.py``).
"""

import asyncio
from typing import List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.domain import (
    AccountInfo,
    Position,
    PositionInfo,
    PositionLeg,
)
from src.infra.exchange.binance_client import BinanceClientError
from src.monitoring.metrics import (
    position_reconciliation_discrepancies_total,
    position_reconciliation_duration_seconds,
    position_reconciliation_last_success_timestamp,
    position_reconciliation_runs_total,
)
from src.position_reconciler.config import PositionReconcilerConfig
from src.position_reconciler.job import PositionReconcilerJob
from src.position_reconciler.models import (
    Discrepancy,
    DiscrepancyType,
    ReconciliationReport,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_account(positions: List[PositionInfo]) -> AccountInfo:
    """Wrap a position list into a minimal valid ``AccountInfo``."""
    return AccountInfo(
        total_initial_margin=0.0,
        total_maint_margin=0.0,
        total_wallet_balance=0.0,
        total_unrealized_profit=0.0,
        total_margin_balance=0.0,
        total_position_initial_margin=0.0,
        total_open_order_initial_margin=0.0,
        total_cross_wallet_balance=0.0,
        total_cross_un_pnl=0.0,
        available_balance=0.0,
        max_withdraw_amount=0.0,
        positions=positions,
    )


def _pi(symbol: str, position_amt: float, position_side: str = "BOTH") -> PositionInfo:
    return PositionInfo(
        symbol=symbol,
        break_even_price=0.0,
        entry_price=0.0,
        is_auto_add_margin=False,
        isolated_margin=0.0,
        isolated_wallet=0.0,
        leverage=1,
        liquidation_price=0.0,
        margin_type="isolated",
        mark_price=0.0,
        position_amt=position_amt,
        position_side=position_side,  # type: ignore[arg-type]
        un_realized_profit=0.0,
        update_time=0,
    )


def _pos(symbol: str, side: str, qty: float) -> Position:
    return Position(
        id=f"pos-{symbol}-{side}",
        strategy_type="pairs_strategy",
        status="OPEN",
        legs=[
            PositionLeg(
                id=f"leg-{symbol}-{side}",
                symbol=symbol,
                side=side,  # type: ignore[arg-type]
                expected_entry_price=100.0,
                entry_price=100.0,
                quantity=qty,
            )
        ],
        total_unrealized_pnl=0.0,
        total_realized_pnl=0.0,
        total_expected_pnl=0.0,
    )


def _build_job(
    *,
    db_positions: List[Position] | None = None,
    exchange_positions: List[PositionInfo] | None = None,
    exchange_error: Exception | None = None,
    config: PositionReconcilerConfig | None = None,
    position_manager: object | None = None,
) -> tuple:
    """Construct a job with mocked ``BasePositionManager`` + ``BinanceClient``.

    Returns ``(job, position_manager_mock, exchange_client_mock)``.
    """
    pm = position_manager if position_manager is not None else MagicMock()
    pm.get_all_active_positions = AsyncMock(return_value=db_positions or [])

    exchange = MagicMock()
    if exchange_error is not None:
        exchange.account_info = AsyncMock(side_effect=exchange_error)
    else:
        exchange.account_info = AsyncMock(
            return_value=_make_account(exchange_positions or [])
        )

    cfg = config or PositionReconcilerConfig()
    job = PositionReconcilerJob(
        position_manager=pm,
        exchange_client=exchange,
        config=cfg,
    )
    return job, pm, exchange


def _metric_value(metric, **labels) -> float:
    """Read a labelled metric sample's value, defaulting to 0.0."""
    try:
        return metric.labels(**labels)._value.get()
    except (AttributeError, KeyError):
        return 0.0


# ---------------------------------------------------------------------------
# ADR-004 § Decision 2 — refuse PortfolioManager injection
# ---------------------------------------------------------------------------


def test_init_rejects_portfolio_manager():
    """``__init__`` must reject a PortfolioManager to enforce ADR-004 § Decision 2.

    ``PortfolioManager.get_all_active_positions()`` ultimately calls
    ``BinanceClient.account_info()`` and aggregates PnL — exactly the
    behaviour ADR-004 forbids for the reconciler read path.
    """
    from src.portfolio_manager import PortfolioManager

    fake_exchange = MagicMock()
    fake_pm_inst = MagicMock(spec=PortfolioManager)
    cfg = PositionReconcilerConfig()

    with pytest.raises(TypeError, match="BasePositionManager"):
        PositionReconcilerJob(
            position_manager=fake_pm_inst,
            exchange_client=fake_exchange,
            config=cfg,
        )


def test_init_accepts_base_position_manager_subclass():
    """A bare ``BasePositionManager`` subclass (not ``PortfolioManager``) is fine."""
    from src.position_manager.base import BasePositionManager

    class _FakePM(BasePositionManager):
        async def create_position(self, signal, execution_result):
            pass

        async def get_positions(self, **kwargs):
            return []

        async def close_position(self, position_id, **kwargs):
            return None

        async def get_position_summary(self, position_id=None):
            return {}

        async def has_active_position(self, strategy_id):
            return False

        async def _persist_position_update(self, position):
            pass

    job = PositionReconcilerJob(
        position_manager=_FakePM(),
        exchange_client=MagicMock(),
        config=PositionReconcilerConfig(),
    )
    assert isinstance(job.position_manager, BasePositionManager)


# ---------------------------------------------------------------------------
# Clean / empty / perfect match
# ---------------------------------------------------------------------------


def test_check_clean_run_returns_report():
    """Empty DB + empty exchange → ``result=clean`` and report with 0 discrepancies."""
    job, pm, exchange = _build_job()

    before_runs = _metric_value(position_reconciliation_runs_total, result="clean")

    report = asyncio.run(job.check())

    assert report is not None
    assert report.discrepancies == []
    assert report.checked == 0

    after_runs = _metric_value(position_reconciliation_runs_total, result="clean")
    assert after_runs == before_runs + 1
    pm.get_all_active_positions.assert_awaited_once()
    exchange.account_info.assert_awaited_once()


def test_check_perfect_match_does_not_alert():
    """Identical DB and exchange positions → no alert, no discrepancy count."""
    db = [_pos("BTCUSDT", "LONG", 0.1)]
    ex = [_pi("BTCUSDT", 0.1)]
    job, _, _ = _build_job(db_positions=db, exchange_positions=ex)

    with patch.object(
        PositionReconcilerJob, "_notify_telegram", new=AsyncMock()
    ) as notify:
        report = asyncio.run(job.check())

    assert report is not None
    assert report.discrepancies == []
    notify.assert_not_awaited()


def test_check_skips_flat_exchange_positions():
    """Binance reports ``position_amt=0`` for closed positions; engine skips them."""
    db = [_pos("BTCUSDT", "LONG", 0.1)]
    ex = [_pi("BTCUSDT", 0.0)]
    job, _, _ = _build_job(db_positions=db, exchange_positions=ex)

    with patch.object(
        PositionReconcilerJob, "_notify_telegram", new=AsyncMock()
    ) as notify:
        report = asyncio.run(job.check())

    assert report is not None
    assert any(
        d.type == DiscrepancyType.MISSING_ON_EXCHANGE for d in report.discrepancies
    )
    notify.assert_awaited_once()


def test_check_handles_none_account_positions():
    """``AccountInfo.positions is None`` (no open positions on Binance at all)."""
    account = _make_account([])  # then set positions=None
    account.positions = None

    exchange = MagicMock()
    exchange.account_info = AsyncMock(return_value=account)
    pm = MagicMock()
    pm.get_all_active_positions = AsyncMock(return_value=[])

    job = PositionReconcilerJob(
        position_manager=pm,
        exchange_client=exchange,
        config=PositionReconcilerConfig(),
    )

    report = asyncio.run(job.check())
    assert report is not None
    assert report.discrepancies == []


# ---------------------------------------------------------------------------
# Discrepancies
# ---------------------------------------------------------------------------


def _expected_disc_value(type_label: str) -> float:
    """Read the counter for a given discrepancy-type label."""
    return position_reconciliation_discrepancies_total.labels(
        type=type_label
    )._value.get()


def test_check_mismatch_increments_mismatch_counter_and_alerts():
    """Single mismatch → result=discrepancies, alert sent, mismatch counter +1."""
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]
    job, _, _ = _build_job(db_positions=db, exchange_positions=ex)

    before_mismatch = _expected_disc_value("mismatch")
    before_runs = _metric_value(
        position_reconciliation_runs_total, result="discrepancies"
    )

    with patch.object(
        PositionReconcilerJob, "_notify_telegram", new=AsyncMock()
    ) as notify:
        report = asyncio.run(job.check())

    assert report is not None
    assert any(d.type == DiscrepancyType.MISMATCH for d in report.discrepancies)
    notify.assert_awaited_once()
    assert _expected_disc_value("mismatch") == before_mismatch + 1
    assert (
        _metric_value(position_reconciliation_runs_total, result="discrepancies")
        == before_runs + 1
    )


def test_check_orphan_increments_orphan_counter():
    db: List[Position] = []
    ex = [_pi("XRPUSDT", 10.0)]
    job, _, _ = _build_job(db_positions=db, exchange_positions=ex)

    before = _expected_disc_value("orphan_on_exchange")
    with patch.object(PositionReconcilerJob, "_notify_telegram", new=AsyncMock()):
        asyncio.run(job.check())
    assert _expected_disc_value("orphan_on_exchange") == before + 1


def test_check_missing_increments_missing_counter():
    db = [_pos("ETHUSDT", "SHORT", 0.5)]
    ex: List[PositionInfo] = []
    job, _, _ = _build_job(db_positions=db, exchange_positions=ex)

    before = _expected_disc_value("missing_on_exchange")
    with patch.object(PositionReconcilerJob, "_notify_telegram", new=AsyncMock()):
        asyncio.run(job.check())
    assert _expected_disc_value("missing_on_exchange") == before + 1


def test_check_mixed_discrepancies_one_alert_with_all_entries():
    """Mixed run: 1 alert, multiple counter increments, all entries in the message."""
    db = [_pos("BTCUSDT", "LONG", 1.0), _pos("ETHUSDT", "SHORT", 0.5)]
    ex = [_pi("BTCUSDT", 0.5), _pi("XRPUSDT", 10.0)]
    job, _, _ = _build_job(db_positions=db, exchange_positions=ex)

    captured: List[str] = []

    async def _capture(msg: str) -> None:
        captured.append(msg)

    with patch.object(PositionReconcilerJob, "_notify_telegram", side_effect=_capture):
        asyncio.run(job.check())

    assert len(captured) == 1
    body = captured[0]
    assert "mismatch" in body
    assert "missing_on_exchange" in body
    assert "orphan_on_exchange" in body
    assert "BTCUSDT" in body
    assert "ETHUSDT" in body
    assert "XRPUSDT" in body


def test_check_alert_message_includes_qty_payload():
    """The alert body must contain both ``db=`` and ``exchange=`` quantities."""
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]
    job, _, _ = _build_job(db_positions=db, exchange_positions=ex)

    captured: List[str] = []

    async def _capture(msg: str) -> None:
        captured.append(msg)

    with patch.object(PositionReconcilerJob, "_notify_telegram", side_effect=_capture):
        asyncio.run(job.check())

    assert len(captured) == 1
    assert "db=" in captured[0]
    assert "exchange=" in captured[0]
    assert "checked:" in captured[0]


# ---------------------------------------------------------------------------
# Cooldown
# ---------------------------------------------------------------------------


def test_check_cooldown_suppresses_duplicate_alert():
    """Same discrepancy on two consecutive ticks within cooldown → 1 alert total."""
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]

    cfg = PositionReconcilerConfig(alert_cooldown_sec=300)
    job, pm, exchange = _build_job(db_positions=db, exchange_positions=ex, config=cfg)

    pm.get_all_active_positions = AsyncMock(return_value=db)
    exchange.account_info = AsyncMock(return_value=_make_account(ex))

    with patch.object(
        PositionReconcilerJob, "_notify_telegram", new=AsyncMock()
    ) as notify:
        r1 = asyncio.run(job.check())
        r2 = asyncio.run(job.check())
    notify.assert_awaited_once()
    assert r1 is not None and r2 is not None


def test_check_cooldown_expires_and_alert_fires_again():
    """Cooldown expired → second tick alerts again."""
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]

    cfg = PositionReconcilerConfig(alert_cooldown_sec=10)
    job, pm, exchange = _build_job(db_positions=db, exchange_positions=ex, config=cfg)
    pm.get_all_active_positions = AsyncMock(return_value=db)
    exchange.account_info = AsyncMock(return_value=_make_account(ex))

    # Pre-seed the cooldown table so the first tick is suppressed,
    # then expire the entry, then run.
    job._last_alert_ts[("mismatch", "BTCUSDT", "LONG")] = 0.0

    with patch.object(
        PositionReconcilerJob, "_notify_telegram", new=AsyncMock()
    ) as notify:
        asyncio.run(job.check())
    assert notify.await_count == 1


def test_check_cooldown_partial_some_signatures_suppressed():
    """3 discrepancies, 2 still in cooldown → alert fires, only 1 timestamp updated."""
    db = [
        _pos("BTCUSDT", "LONG", 1.0),
        _pos("ETHUSDT", "SHORT", 0.5),
        _pos("XRPUSDT", "LONG", 100.0),
    ]
    ex = [
        _pi("BTCUSDT", 0.5),
        _pi("ETHUSDT", 0.0),  # missing
        _pi("XRPUSDT", 0.0),  # missing
    ]

    cfg = PositionReconcilerConfig(alert_cooldown_sec=300)
    job, pm, exchange = _build_job(db_positions=db, exchange_positions=ex, config=cfg)
    pm.get_all_active_positions = AsyncMock(return_value=db)
    exchange.account_info = AsyncMock(return_value=_make_account(ex))

    # Pre-seed two of the three signatures as "just alerted" (now).
    import time as _time

    now_ts = _time.time()
    job._last_alert_ts[("mismatch", "BTCUSDT", "LONG")] = now_ts
    job._last_alert_ts[("missing_on_exchange", "ETHUSDT", "SHORT")] = now_ts

    with patch.object(
        PositionReconcilerJob, "_notify_telegram", new=AsyncMock()
    ) as notify:
        asyncio.run(job.check())
    notify.assert_awaited_once()
    # Only the new signature (XRPUSDT) was credited; the two pre-seeded
    # timestamps must remain unchanged.
    assert job._last_alert_ts[("missing_on_exchange", "XRPUSDT", "LONG")] > 0
    assert job._last_alert_ts[("mismatch", "BTCUSDT", "LONG")] == now_ts
    assert job._last_alert_ts[("missing_on_exchange", "ETHUSDT", "SHORT")] == now_ts


# ---------------------------------------------------------------------------
# Error containment
# ---------------------------------------------------------------------------


def test_check_binance_error_increments_error_counter_no_alert():
    """A ``BinanceClientError`` is contained; no alert, ``result=error``."""
    job, _, _ = _build_job(
        exchange_error=BinanceClientError("rate limit"),
    )

    before_error = _metric_value(position_reconciliation_runs_total, result="error")
    with patch.object(
        PositionReconcilerJob, "_notify_telegram", new=AsyncMock()
    ) as notify:
        report = asyncio.run(job.check())
    notify.assert_not_awaited()
    assert report is None
    assert (
        _metric_value(position_reconciliation_runs_total, result="error")
        == before_error + 1
    )


def test_check_generic_exception_is_contained():
    """Any non-Binance exception must also be contained (logged, not raised)."""
    pm = MagicMock()
    pm.get_all_active_positions = AsyncMock(side_effect=RuntimeError("DB down"))
    job = PositionReconcilerJob(
        position_manager=pm,
        exchange_client=MagicMock(),
        config=PositionReconcilerConfig(),
    )

    with patch.object(
        PositionReconcilerJob, "_notify_telegram", new=AsyncMock()
    ) as notify:
        report = asyncio.run(job.check())
    notify.assert_not_awaited()
    assert report is None


def test_check_error_does_not_update_last_success_timestamp():
    """``last_success_timestamp`` must only update on a successful run (clean)."""
    job, _, _ = _build_job(exchange_error=BinanceClientError("timeout"))

    before = position_reconciliation_last_success_timestamp._value.get()
    with patch.object(PositionReconcilerJob, "_notify_telegram", new=AsyncMock()):
        asyncio.run(job.check())
    after = position_reconciliation_last_success_timestamp._value.get()
    assert after == before  # unchanged


def test_check_clean_updates_last_success_timestamp():
    """A clean run updates ``last_success_timestamp``."""
    job, _, _ = _build_job()
    before = position_reconciliation_last_success_timestamp._value.get()
    asyncio.run(job.check())
    after = position_reconciliation_last_success_timestamp._value.get()
    assert after > before


# ---------------------------------------------------------------------------
# Re-entrancy
# ---------------------------------------------------------------------------


def test_check_concurrent_call_is_skipped():
    """A second ``check()`` while the first is in flight is a no-op."""
    pm = MagicMock()
    started = asyncio.Event()
    release = asyncio.Event()
    call_count = 0

    async def _slow_get():
        nonlocal call_count
        call_count += 1
        started.set()
        await release.wait()
        return []

    pm.get_all_active_positions = _slow_get

    exchange = MagicMock()
    exchange.account_info = AsyncMock(return_value=_make_account([]))

    job = PositionReconcilerJob(
        position_manager=pm,
        exchange_client=exchange,
        config=PositionReconcilerConfig(),
    )

    async def _run_concurrent():
        t1 = asyncio.create_task(job.check())
        await started.wait()
        t2 = asyncio.create_task(job.check())
        release.set()
        r1, r2 = await asyncio.gather(t1, t2)
        return r1, r2

    r1, r2 = asyncio.run(_run_concurrent())
    assert r1 is not None
    assert r2 is None  # second caller was a no-op
    assert call_count == 1


# ---------------------------------------------------------------------------
# Telegram transport errors
# ---------------------------------------------------------------------------


def test_check_telegram_transport_error_does_not_break_run():
    """A failure in send_message is logged/swallowed; the run still returns a report."""
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]
    job, _, _ = _build_job(db_positions=db, exchange_positions=ex)

    with patch(
        "src.position_reconciler.job.PositionReconcilerJob._notify_telegram",
        new=AsyncMock(side_effect=RuntimeError("pyrogram offline")),
    ):
        report = asyncio.run(job.check())  # must not raise
    assert report is not None


# ---------------------------------------------------------------------------
# Duration metric
# ---------------------------------------------------------------------------


def test_check_duration_histogram_observes_value():
    """The duration histogram is observed on every run (success path)."""
    job, _, _ = _build_job()
    samples_before = list(position_reconciliation_duration_seconds.collect())[0].samples
    count_before = next(s.value for s in samples_before if s.name.endswith("_count"))
    asyncio.run(job.check())
    samples_after = list(position_reconciliation_duration_seconds.collect())[0].samples
    count_after = next(s.value for s in samples_after if s.name.endswith("_count"))
    assert count_after == count_before + 1


# ---------------------------------------------------------------------------
# Format helper
# ---------------------------------------------------------------------------


def test_format_alert_message_shape():
    """Sanity-check the alert body format."""
    job, _, _ = _build_job()
    report = ReconciliationReport(
        checked=2,
        discrepancies=[
            Discrepancy(
                type=DiscrepancyType.MISMATCH,
                symbol="BTCUSDT",
                side="LONG",
                db_qty=1.0,
                exchange_qty=0.5,
            ),
        ],
        duration_ms=12.0,
    )
    body = job._format_alert_message(report)
    assert "Position reconciliation found discrepancies" in body
    assert "checked: 2" in body
    assert "[mismatch]" in body
    assert "BTCUSDT LONG" in body
    assert "db=1.0" in body
    assert "exchange=0.5" in body
