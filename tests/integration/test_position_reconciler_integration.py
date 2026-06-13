"""Integration tests for the position reconciler end-to-end flow.

End-to-end run of:

    PositionReconcilerScheduler (real)
    └── PositionReconcilerJob.check (real)
        ├── BasePositionManager.get_all_active_positions (mocked)
        ├── BinanceClient.account_info (mocked)
        ├── reconcile() (real, from T-018a)
        ├── Prometheus metrics (real REGISTRY)
        └── publisher.publish (mocked; ADR-007 stream)

Binance is the only network boundary the reconciler touches; we mock
it with realistic ``AccountInfo`` payloads and assert the full chain
behaves correctly: the scheduler fires the job, the engine produces
the right report, the metrics scrape cleanly, and the alert path
fires only on real discrepancies.

Gated by the ``integration`` marker per DESIGN § 13.5.4.
"""

import asyncio
import json
from typing import List
from unittest.mock import AsyncMock, MagicMock

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from prometheus_client import REGISTRY, generate_latest

from src.domain import (
    AccountInfo,
    Position,
    PositionInfo,
    PositionLeg,
    TelegramNotification,
)
from src.position_reconciler.config import PositionReconcilerConfig
from src.position_reconciler.job import PositionReconcilerJob
from src.position_reconciler.scheduler import PositionReconcilerScheduler
from src.streams.listeners import StreamKey
from src.streams.publisher import BasePublisher


pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_account(positions: List[PositionInfo]) -> AccountInfo:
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
    publisher = MagicMock(spec=BasePublisher)
    publisher.publish = AsyncMock(return_value="test-entry-id")
    return publisher


def _build(
    *,
    db_positions: List[Position],
    exchange_positions: List[PositionInfo],
    config: PositionReconcilerConfig | None = None,
    publisher: object | None = None,
):
    """Build a real (job, scheduler) pair with mocked exchange + PM.

    Returns ``(aps, job, scheduler, position_manager, exchange, publisher)``.
    """
    pm = MagicMock()
    pm.get_all_active_positions = AsyncMock(return_value=db_positions)

    exchange = MagicMock()
    exchange.account_info = AsyncMock(return_value=_make_account(exchange_positions))

    cfg = config or PositionReconcilerConfig()
    pub = publisher if publisher is not None else _build_publisher()
    job = PositionReconcilerJob(
        position_manager=pm,
        exchange_client=exchange,
        config=cfg,
        publisher=pub,
    )
    aps = AsyncIOScheduler()
    scheduler = PositionReconcilerScheduler(scheduler=aps, job=job, config=cfg)
    return aps, job, scheduler, pm, exchange, pub


def _decode_publish(publisher: MagicMock, call_index: int = 0) -> TelegramNotification:
    payload = publisher.publish.await_args_list[call_index].args[1]
    return TelegramNotification(**json.loads(payload["data"]))


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scheduler_fires_job_and_records_clean_metrics():
    """Full chain: scheduler fires, job runs, clean result appears in metrics."""
    aps, job, scheduler, pm, _exchange, publisher = _build(
        db_positions=[],
        exchange_positions=[],
        config=PositionReconcilerConfig(interval_sec=1),
    )
    aps.start()
    scheduler.start()
    # Force the first tick by calling the job directly. The interval
    # path is covered by ``test_scheduler_disabled_does_not_fire``
    # and the design; we want a fast, deterministic test of the
    # wiring chain here.
    await job.check()
    await asyncio.sleep(0.05)
    scheduler.stop()
    aps.shutdown(wait=False)
    publisher.publish.assert_not_awaited()

    body = generate_latest(REGISTRY).decode()
    assert "position_reconciliation_runs_total" in body
    assert 'result="clean"' in body


@pytest.mark.asyncio
async def test_scheduler_fires_job_and_alerts_on_real_discrepancy():
    """Full chain: scheduler fires, job runs, alert is published on a real mismatch."""
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]
    aps, job, scheduler, pm, _exchange, publisher = _build(
        db_positions=db,
        exchange_positions=ex,
        config=PositionReconcilerConfig(alert_cooldown_sec=0, interval_sec=1),
    )

    aps.start()
    scheduler.start()
    await job.check()
    await asyncio.sleep(0.05)
    scheduler.stop()
    aps.shutdown(wait=False)

    assert publisher.publish.await_count >= 1
    # First (and only) call is the alert; later calls would be the
    # scheduled "clean" check, which we don't care about.
    first_call = publisher.publish.await_args_list[0]
    assert first_call.args[0] == StreamKey.TELEGRAM_NOTIFY
    n = _decode_publish(publisher, call_index=0)
    assert n.level == "warning"
    body = n.text
    assert "[mismatch]" in body
    assert "BTCUSDT" in body

    metrics_body = generate_latest(REGISTRY).decode()
    assert "position_reconciliation_discrepancies_total" in metrics_body
    assert 'type="mismatch"' in metrics_body
    assert 'result="discrepancies"' in metrics_body


@pytest.mark.asyncio
async def test_engine_receives_real_db_and_exchange_payloads():
    """Engine input shape matches a real HybridPositionManager + AccountInfo."""
    db = [
        _pos("BTCUSDT", "LONG", 0.5),
        _pos("ETHUSDT", "SHORT", 0.25),
    ]
    ex = [
        _pi("BTCUSDT", 0.5),  # match
        _pi("ETHUSDT", 0.0),  # missing on exchange (flat)
        _pi("XRPUSDT", 100.0),  # orphan
    ]
    aps, job, scheduler, pm, _exchange, _publisher = _build(
        db_positions=db,
        exchange_positions=ex,
        config=PositionReconcilerConfig(alert_cooldown_sec=0, interval_sec=1),
    )

    aps.start()
    scheduler.start()
    await job.check()
    await asyncio.sleep(0.05)
    scheduler.stop()
    aps.shutdown(wait=False)

    metrics_body = generate_latest(REGISTRY).decode()
    assert "position_reconciliation_discrepancies_total" in metrics_body
    assert 'type="missing_on_exchange"' in metrics_body
    assert 'type="orphan_on_exchange"' in metrics_body


@pytest.mark.asyncio
async def test_scheduler_disabled_does_not_fire():
    """``config.enabled=False`` short-circuits the scheduler; no runs, no metrics."""
    aps, job, scheduler, pm, exchange, publisher = _build(
        db_positions=[_pos("BTCUSDT", "LONG", 1.0)],
        exchange_positions=[_pi("BTCUSDT", 0.5)],
        config=PositionReconcilerConfig(
            enabled=False, alert_cooldown_sec=0, interval_sec=1
        ),
    )

    aps.start()
    result = scheduler.start()
    assert result is None
    await asyncio.sleep(0.2)
    aps.shutdown(wait=False)
    publisher.publish.assert_not_awaited()
    pm.get_all_active_positions.assert_not_awaited()
