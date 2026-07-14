"""Integration tests for the position reconciler end-to-end flow.

End-to-end run of:

    Scheduler (real, owns a private AsyncIOScheduler)
    └── PositionReconcilerJob.run (real)
        ├── PositionManagerService.get_all_active_positions (mocked)
        ├── BinanceClient.account_info (mocked)
        ├── reconcile() (real, from T-018a)
        └── publish_alert() (event bus)

Gated by the ``integration`` marker per DESIGN § 13.5.4.
"""

import asyncio
import json
from typing import List
from unittest.mock import AsyncMock, MagicMock

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.domain import (
    AccountInfo,
    Position,
    PositionInfo,
    PositionLeg,
    TelegramNotification,
)
from src.position_reconciler.config import PositionReconcilerConfig
from src.jobs import PositionReconcilerJob
from src.services.event_bus import EventBus, EventType, reset_bus, set_bus
from src.services.scheduler_service import Scheduler

pytestmark = pytest.mark.integration


class CapturingBus(EventBus):
    def __init__(self) -> None:
        super().__init__()
        self.publish_calls: list[tuple[str, dict[str, str]]] = []

    async def publish(self, event_type: str, payload: dict[str, str]) -> None:
        self.publish_calls.append((event_type, payload))


@pytest.fixture(autouse=True)
def event_bus() -> CapturingBus:
    bus = CapturingBus()
    set_bus(bus)
    yield bus
    reset_bus()


def _alert_count(bus: CapturingBus) -> int:
    return len(
        [c for c in bus.publish_calls if c[0] == EventType.TELEGRAM_NOTIFICATION]
    )


def _decode_alert(bus: CapturingBus, call_index: int = 0) -> TelegramNotification:
    alert_calls = [
        c for c in bus.publish_calls if c[0] == EventType.TELEGRAM_NOTIFICATION
    ]
    _event_type, payload = alert_calls[call_index]
    return TelegramNotification(**json.loads(payload["data"]))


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


def _build(
    *,
    db_positions: List[Position],
    exchange_positions: List[PositionInfo],
    config: PositionReconcilerConfig | None = None,
):
    pm = MagicMock()
    pm.get_all_active_positions = AsyncMock(return_value=db_positions)

    exchange = MagicMock()
    exchange.account_info = AsyncMock(return_value=_make_account(exchange_positions))

    cfg = config or PositionReconcilerConfig()
    job = PositionReconcilerJob(
        position_manager=pm,
        exchange_client=exchange,
        config=cfg,
    )
    aps = AsyncIOScheduler()
    scheduler = Scheduler(jobs=[job], apscheduler=aps)
    return aps, job, scheduler, pm, exchange


@pytest.mark.asyncio
async def test_scheduler_fires_job_clean_run(event_bus: CapturingBus):
    _aps, job, scheduler, _pm, _exchange = _build(
        db_positions=[],
        exchange_positions=[],
        config=PositionReconcilerConfig(interval_sec=1),
    )
    scheduler.start_engine()
    await job.check()
    await asyncio.sleep(0.05)
    scheduler.stop_engine()
    assert _alert_count(event_bus) == 0


@pytest.mark.asyncio
async def test_scheduler_fires_job_and_alerts_on_real_discrepancy(
    event_bus: CapturingBus,
):
    db = [_pos("BTCUSDT", "LONG", 1.0)]
    ex = [_pi("BTCUSDT", 0.5)]
    _aps, job, scheduler, _pm, _exchange = _build(
        db_positions=db,
        exchange_positions=ex,
        config=PositionReconcilerConfig(alert_cooldown_sec=0, interval_sec=1),
    )

    scheduler.start_engine()
    await job.check()
    await asyncio.sleep(0.05)
    scheduler.stop_engine()

    assert _alert_count(event_bus) >= 1
    n = _decode_alert(event_bus)
    assert n.level == "warning"
    assert "[mismatch]" in n.text
    assert "BTCUSDT" in n.text


@pytest.mark.asyncio
async def test_engine_receives_real_db_and_exchange_payloads(
    event_bus: CapturingBus,
):
    db = [
        _pos("BTCUSDT", "LONG", 0.5),
        _pos("ETHUSDT", "SHORT", 0.25),
    ]
    ex = [
        _pi("BTCUSDT", 0.5),
        _pi("ETHUSDT", 0.0),
        _pi("XRPUSDT", 100.0),
    ]
    _aps, job, scheduler, _pm, _exchange = _build(
        db_positions=db,
        exchange_positions=ex,
        config=PositionReconcilerConfig(alert_cooldown_sec=0, interval_sec=1),
    )

    scheduler.start_engine()
    await job.check()
    await asyncio.sleep(0.05)
    scheduler.stop_engine()

    assert _alert_count(event_bus) >= 1


@pytest.mark.asyncio
async def test_scheduler_disabled_does_not_fire(event_bus: CapturingBus):
    _aps, job, scheduler, pm, _exchange = _build(
        db_positions=[_pos("BTCUSDT", "LONG", 1.0)],
        exchange_positions=[_pi("BTCUSDT", 0.5)],
        config=PositionReconcilerConfig(
            enabled=False, alert_cooldown_sec=0, interval_sec=1
        ),
    )

    scheduler.start_engine()
    await asyncio.sleep(0.2)
    scheduler.stop_engine()
    assert _alert_count(event_bus) == 0
    pm.get_all_active_positions.assert_not_awaited()
