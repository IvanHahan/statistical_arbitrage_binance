"""Unit tests for ``PositionReconcilerJob``.

Covers:
- Pure happy paths: clean run, discrepancies run, no-side-effects on
  success.
- Metric surface: 4 metrics, correct labels, ``last_success_timestamp``
  only updated on clean runs.
- Alert path: one message per run, formatted correctly, swallowed
  publisher errors, per-signature cooldown suppression and expiry.
- Error containment: ``BinanceClientError`` and arbitrary exceptions
  must not propagate; the run is counted as ``result="error"`` and no
  alert is sent.
- Re-entrancy: concurrent ``check()`` calls are coalesced.
- ADR-004 § Decision 2: ``__init__`` refuses a ``PortfolioManager`` to
  prevent silent regression of the read path.
- ADR-007: alerts are published on the ``telegram:notify`` stream via
  ``src.utils.alerts.publish_alert``; the job no longer calls the
  Telegram bot directly.

The job's behaviour depends on ``reconcile`` (T-018a). The engine is
not patched here — we feed it real inputs (small DB + small exchange
slices) and assert on the side-effects (metrics + alert publish), not
on the report contents (those are engine's responsibility and already
covered in ``test_position_reconciler_engine.py``).
"""

import asyncio
import json
from typing import List
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.domain import (
    AccountInfo,
    Position,
    PositionInfo,
    PositionLeg,
    TelegramNotification,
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
from src.streams.listeners import StreamKey
from src.streams.publisher import BasePublisher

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


def _build_publisher() -> MagicMock:
    """Mock publisher with a captured ``publish`` callable."""
    publisher = MagicMock(spec=BasePublisher)
    publisher.publish = AsyncMock(return_value="test-entry-id")
    return publisher


def _build_job(
    *,
    db_positions: List[Position] | None = None,
    exchange_positions: List[PositionInfo] | None = None,
    exchange_error: Exception | None = None,
    config: PositionReconcilerConfig | None = None,
    position_manager: object | None = None,
    publisher: object | None = None,
) -> tuple:
    """Construct a job with mocked ``BasePositionManager`` + ``BinanceClient``.

    Returns ``(job, position_manager_mock, exchange_client_mock, publisher_mock)``.
    The publisher mock is the T-021 migration target — tests now assert on
    ``publisher.publish`` instead of patching ``_notify_telegram``.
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
    pub = publisher if publisher is not None else _build_publisher()
    job = PositionReconcilerJob(
        position_manager=pm,
        exchange_client=exchange,
        config=cfg,
        publisher=pub,
    )
    return job, pm, exchange, pub


def _metric_value(metric, **labels) -> float:
    """Read a labelled metric sample's value, defaulting to 0.0."""
    try:
        return metric.labels(**labels)._value.get()
    except (AttributeError, KeyError):
        return 0.0


def _published_notification(
    publisher: MagicMock, call_index: int = 0
) -> TelegramNotification:
    """Decode the ``data`` JSON on the i'th ``publisher.publish`` call."""
    call = publisher.publish.await_args_list[call_index]
    payload = call.args[1]
    assert payload.get(
        "data"
    ), f"expected 'data' key in publish payload, got {payload!r}"
    return TelegramNotification(**json.loads(payload["data"]))


# ---------------------------------------------------------------------------
# ADR-004 § Decision 2 — refuse PortfolioManager injection
# ---------------------------------------------------------------------------


def test_init_refuses_portfolio_manager():
    """The job's ``__init__`` must reject a ``PortfolioManager`` injection."""
    from src.portfolio_manager import PortfolioManager

    pm = MagicMock(spec=PortfolioManager)
    exchange = MagicMock()
    with pytest.raises(TypeError, match="PortfolioManager"):
        PositionReconcilerJob(
            position_manager=pm,
            exchange_client=exchange,
            config=PositionReconcilerConfig(),
            publisher=_build_publisher(),
        )


def test_init_refuses_portfolio_manager_subclass():
    """Subclasses of ``PortfolioManager`` are also rejected."""
    from src.portfolio_manager import PortfolioManager

    class _SubPortfolioManager(PortfolioManager):
        pass

    pm = MagicMock(spec=_SubPortfolioManager)
    exchange = MagicMock()
    with pytest.raises(TypeError, match="PortfolioManager"):
        PositionReconcilerJob(
            position_manager=pm,
            exchange_client=exchange,
            config=PositionReconcilerConfig(),
            publisher=_build_publisher(),
        )


def test_init_accepts_base_position_manager():
    """A ``BasePositionManager`` is accepted without error."""
    from src.position_manager.base import BasePositionManager

    pm = MagicMock(spec=BasePositionManager)
    exchange = MagicMock()
    job = PositionReconcilerJob(
        position_manager=pm,
        exchange_client=exchange,
        config=PositionReconcilerConfig(),
        publisher=_build_publisher(),
    )
    assert job.position_manager is pm
    assert job.config is not None


# ---------------------------------------------------------------------------
# Happy path / no-op
# ---------------------------------------------------------------------------


def test_check_clean_run_records_clean_metric_and_no_alert():
    """A clean tick increments ``result=clean`` and never publishes."""
    job, pm, exchange, publisher = _build_job()

    before_runs = _metric_value(position_reconciliation_runs_total, result="clean")
    report = asyncio.run(job.check())

    assert report is not None
    assert report.discrepancies == []
    assert (
        _metric_value(position_reconciliation_runs_total, result="clean")
        == before_runs + 1
    )
    pm.get_all_active_positions.assert_awaited_once()
    exchange.account_info.assert_awaited_once()
    publisher.publish.assert_not_awaited()


def test_check_perfect_match_does_not_alert():
    """Identical DB and exchange positions → no alert, no discrepancy count."""
    db = [_pos("BTCUSDT", "LONG", 0.1)]
    ex = [_pi("BTCUSDT", 0.1)]
    job, _, _, publisher = _build_job(db_positions=db, exchange_positions=ex)

    report = asyncio.run(job.check())

    assert report is not None
    assert report.discrepancies == []
    publisher.publish.assert_not_awaited()


def test_check_skips_flat_exchange_positions():
    """Binance reports ``position_amt=0`` for closed positions; engine skips them."""
    db = [_pos("BTCUSDT", "LONG", 0.1)]
    ex = [_pi("BTCUSDT", 0.0)]
    job, _, _, publisher = _build_job(db_positions=db, exchange_positions=ex)

    report = asyncio.run(job.check())

    assert report is not None
    assert any(
        d.type == DiscrepancyType.MISSING_ON_EXCHANGE for d in report.discrepancies
    )
    publisher.publish.assert_awaited_once()
    n = _published_notification(publisher)
    assert n.level == "warning"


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
        publisher=_build_publisher(),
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
    job, _, _, publisher = _build_job(db_positions=db, exchange_positions=ex)

    before_mismatch = _expected_disc_value("mismatch")
    before_runs = _metric_value(
        position_reconciliation_runs_total, result="discrepancies"
    )

    report = asyncio.run(job.check())

    assert report is not None
    assert any(d.type == DiscrepancyType.MISMATCH for d in report.discrepancies)
    publisher.publish.assert_awaited_once()
    assert _published_notification(publisher).level == "warning"
    assert _expected_disc_value("mismatch") == before_mismatch + 1
    assert (
        _metric_value(position_reconciliation_runs_total, result="discrepancies")
        == before_runs + 1
    )


def test_check_orphan_increments_orphan_counter():
    db: List[Position] = []
    ex = [_pi("XRPUSDT", 10.0)]
    job, _, _, _ = _build_job(db_positions=db, exchange_positions=ex)

    before = _expected_disc_value("orphan_on_exchange")
    asyncio.run(job.check())
    assert _expected_disc_value("orphan_on_exchange") == before + 1


def test_check_missing_increments_missing_counter():
    db = [_pos("ETHUSDT", "SHORT", 0.5)]
    ex: List[PositionInfo] = []
    job, _, _, _ = _build_job(db_positions=db, exchange_positions=ex)

    before = _expected_disc_value("missing_on_exchange")
    asyncio.run(job.check())
    assert _expected_disc_value("missing_on_exchange") == before + 1


def test_check_mixed_discrepancies_one_alert_with_all_entries():
    """Mixed run: 1 alert, multiple counter increments, all entries in the message."""
    db = [_pos("BTCUSDT", "LONG", 1.0), _pos("ETHUSDT", "SHORT", 0.5)]
    ex = [_pi("BTCUSDT", 0.5), _pi("XRPUSDT", 10.0)]
    job, _, _, publisher = _build_job(db_positions=db, exchange_positions=ex)

    asyncio.run(job.check())

    publisher.publish.assert_awaited_once()
    n = _published_notification(publisher)
    assert n.level == "warning"
    body = n.text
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
    job, _, _, publisher = _build_job(db_positions=db, exchange_positions=ex)

    asyncio.run(job.check())

    publisher.publish.assert_awaited_once()
    body = _published_notification(publisher).text
    assert "db=" in body
    assert "exchange=" in body
    assert "checked:" in body


def test_check_publishes_on_telegram_notify_stream():
    """The published stream key is the binding ``telegram:notify``."""
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]
    job, _, _, publisher = _build_job(db_positions=db, exchange_positions=ex)

    asyncio.run(job.check())

    publisher.publish.assert_awaited_once()
    call = publisher.publish.await_args
    assert call.args[0] == StreamKey.TELEGRAM_NOTIFY


# ---------------------------------------------------------------------------
# Cooldown
# ---------------------------------------------------------------------------


def test_check_cooldown_suppresses_duplicate_alert():
    """Same discrepancy on two consecutive ticks within cooldown → 1 alert total."""
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]

    cfg = PositionReconcilerConfig(alert_cooldown_sec=300)
    job, pm, exchange, publisher = _build_job(
        db_positions=db, exchange_positions=ex, config=cfg
    )

    pm.get_all_active_positions = AsyncMock(return_value=db)
    exchange.account_info = AsyncMock(return_value=_make_account(ex))

    r1 = asyncio.run(job.check())
    r2 = asyncio.run(job.check())
    publisher.publish.assert_awaited_once()
    assert r1 is not None and r2 is not None


def test_check_cooldown_expires_and_alert_fires_again():
    """Cooldown expired → second tick alerts again."""
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]

    cfg = PositionReconcilerConfig(alert_cooldown_sec=10)
    job, pm, exchange, publisher = _build_job(
        db_positions=db, exchange_positions=ex, config=cfg
    )
    pm.get_all_active_positions = AsyncMock(return_value=db)
    exchange.account_info = AsyncMock(return_value=_make_account(ex))

    # Pre-seed the cooldown table so the first tick is suppressed,
    # then expire the entry, then run.
    job._last_alert_ts[("mismatch", "BTCUSDT", "LONG")] = 0.0

    asyncio.run(job.check())
    assert publisher.publish.await_count == 1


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
    job, pm, exchange, publisher = _build_job(
        db_positions=db, exchange_positions=ex, config=cfg
    )
    pm.get_all_active_positions = AsyncMock(return_value=db)
    exchange.account_info = AsyncMock(return_value=_make_account(ex))

    # Pre-seed two of the three signatures as "just alerted" (now).
    import time as _time

    now_ts = _time.time()
    job._last_alert_ts[("mismatch", "BTCUSDT", "LONG")] = now_ts
    job._last_alert_ts[("missing_on_exchange", "ETHUSDT", "SHORT")] = now_ts

    asyncio.run(job.check())
    publisher.publish.assert_awaited_once()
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
    job, _, _, publisher = _build_job(
        exchange_error=BinanceClientError("rate limit"),
    )

    before_error = _metric_value(position_reconciliation_runs_total, result="error")
    report = asyncio.run(job.check())
    publisher.publish.assert_not_awaited()
    assert report is None
    assert (
        _metric_value(position_reconciliation_runs_total, result="error")
        == before_error + 1
    )


def test_check_generic_exception_is_contained():
    """Any non-Binance exception must also be contained (logged, not raised)."""
    pm = MagicMock()
    pm.get_all_active_positions = AsyncMock(side_effect=RuntimeError("DB down"))
    publisher = _build_publisher()
    job = PositionReconcilerJob(
        position_manager=pm,
        exchange_client=MagicMock(),
        config=PositionReconcilerConfig(),
        publisher=publisher,
    )

    report = asyncio.run(job.check())
    publisher.publish.assert_not_awaited()
    assert report is None


def test_check_error_does_not_update_last_success_timestamp():
    """``last_success_timestamp`` must only update on a successful run (clean)."""
    job, _, _, _ = _build_job(exchange_error=BinanceClientError("timeout"))

    before = position_reconciliation_last_success_timestamp._value.get()
    asyncio.run(job.check())
    after = position_reconciliation_last_success_timestamp._value.get()
    assert after == before  # unchanged


def test_check_clean_updates_last_success_timestamp():
    """A clean run updates ``last_success_timestamp``."""
    job, _, _, _ = _build_job()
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
        publisher=_build_publisher(),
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
# Publisher transport errors (T-021c — moved swallow from producer to
# consumer, but cooldown credit still happens on producer-side failure
# per the T-018 binding decision).
# ---------------------------------------------------------------------------


def test_check_publisher_failure_does_not_break_run():
    """A failure in publisher.publish is contained; the run still returns a report.

    Per the T-018 binding decision (HANDOFF.md "Telegram transport error
    containment"), cooldown is still credited on failure to prevent
    spam when the bus is down. The next tick re-attempts.
    """
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]
    publisher = _build_publisher()
    publisher.publish = AsyncMock(side_effect=RuntimeError("redis down"))
    job, _, _, _ = _build_job(
        db_positions=db, exchange_positions=ex, publisher=publisher
    )

    report = asyncio.run(job.check())  # must not raise
    assert report is not None
    assert report.discrepancies  # alert was attempted
    # Cooldown timestamp was credited on the failure (T-018 invariant).
    assert job._last_alert_ts[("mismatch", "BTCUSDT", "LONG")] > 0


# ---------------------------------------------------------------------------
# Duration metric
# ---------------------------------------------------------------------------


def test_check_duration_histogram_observes_value():
    """The duration histogram is observed on every run (success path)."""
    job, _, _, _ = _build_job()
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
    job, _, _, _ = _build_job()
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
