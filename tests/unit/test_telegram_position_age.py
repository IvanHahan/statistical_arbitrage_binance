"""Unit tests for position age formatting in Telegram handlers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.domain import Position, PositionLeg
from src.telegram_bot.handlers import (
    _format_position_age,
    format_position_concise,
    format_position_message,
)


def _position(
    *,
    status: str = "OPEN",
    entry_time: datetime | None = None,
    close_time: datetime | None = None,
) -> Position:
    now = datetime.now(timezone.utc)
    return Position(
        id="abcdef12-3456-7890-abcd-ef1234567890",
        strategy_type="basket_strategy_2",
        status=status,  # type: ignore[arg-type]
        entry_time=entry_time or (now - timedelta(hours=2, minutes=15)),
        close_time=close_time,
        total_unrealized_pnl=-1.25,
        total_realized_pnl=0.0 if status == "OPEN" else -1.25,
        metadata={"position_budget_usd": 100},
        legs=[
            PositionLeg(
                symbol="AMDUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=50.0,
                expected_entry_price=50.0,
            ),
            PositionLeg(
                symbol="SPYUSDT",
                side="SHORT",
                quantity=1.0,
                entry_price=50.0,
                expected_entry_price=50.0,
            ),
        ],
    )


def test_format_position_age_open():
    pos = _position(entry_time=datetime.now(timezone.utc) - timedelta(hours=2, minutes=5))
    assert _format_position_age(pos) == "2h 5m"


def test_format_position_age_closed_uses_close_time():
    entry = datetime(2026, 7, 18, 10, 0, tzinfo=timezone.utc)
    close = datetime(2026, 7, 18, 13, 30, tzinfo=timezone.utc)
    pos = _position(status="CLOSED", entry_time=entry, close_time=close)
    assert _format_position_age(pos) == "3h 30m"


def test_format_position_concise_includes_age():
    pos = _position(entry_time=datetime.now(timezone.utc) - timedelta(minutes=45))
    text = format_position_concise(pos)
    assert "45m" in text
    assert "PnL" in text


def test_format_position_message_open_includes_open_for():
    pos = _position(entry_time=datetime.now(timezone.utc) - timedelta(hours=1))
    text = format_position_message(pos)
    assert "Open for: 1h 0m" in text


def test_format_position_message_closed_includes_held():
    entry = datetime(2026, 7, 18, 10, 0, tzinfo=timezone.utc)
    close = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)
    pos = _position(status="CLOSED", entry_time=entry, close_time=close)
    text = format_position_message(pos)
    assert "Held: 2h 0m" in text
