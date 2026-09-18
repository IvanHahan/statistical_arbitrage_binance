"""Unit tests for US equity RTH helpers."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from src.utils.market_hours import (
    TradingSessionConfig,
    is_session_open,
    next_agent_run,
    next_session_open,
)

NY = ZoneInfo("America/New_York")


@pytest.fixture
def cfg() -> TradingSessionConfig:
    return TradingSessionConfig(
        enabled=True,
        timezone="America/New_York",
        weekdays=[0, 1, 2, 3, 4],
        open="09:30",
        close="16:00",
        agent_run="10:00",
        discovery_hours="10-15",
    )


def test_disabled_session_always_open(cfg: TradingSessionConfig) -> None:
    closed = TradingSessionConfig(enabled=False)
    weekend = datetime(2026, 9, 19, 12, 0, tzinfo=NY)  # Saturday
    assert is_session_open(weekend, closed) is True
    assert next_session_open(weekend, closed) is None


def test_weekday_before_open(cfg: TradingSessionConfig) -> None:
    now = datetime(2026, 9, 18, 9, 0, tzinfo=NY)  # Friday
    assert is_session_open(now, cfg) is False


def test_weekday_at_open(cfg: TradingSessionConfig) -> None:
    now = datetime(2026, 9, 18, 9, 30, tzinfo=NY)
    assert is_session_open(now, cfg) is True


def test_weekday_during_session(cfg: TradingSessionConfig) -> None:
    now = datetime(2026, 9, 18, 12, 0, tzinfo=NY)
    assert is_session_open(now, cfg) is True


def test_weekday_at_close_is_closed(cfg: TradingSessionConfig) -> None:
    now = datetime(2026, 9, 18, 16, 0, tzinfo=NY)
    assert is_session_open(now, cfg) is False


def test_weekend_closed(cfg: TradingSessionConfig) -> None:
    now = datetime(2026, 9, 19, 12, 0, tzinfo=NY)  # Saturday
    assert is_session_open(now, cfg) is False


def test_next_open_same_day_before_open(cfg: TradingSessionConfig) -> None:
    now = datetime(2026, 9, 18, 8, 0, tzinfo=NY)  # Friday
    nxt = next_session_open(now, cfg)
    assert nxt is not None
    local = nxt.astimezone(NY)
    assert local.date() == now.date()
    assert local.hour == 9 and local.minute == 30


def test_next_open_friday_evening_to_monday(cfg: TradingSessionConfig) -> None:
    now = datetime(2026, 9, 18, 20, 0, tzinfo=NY)  # Friday night
    nxt = next_session_open(now, cfg)
    assert nxt is not None
    local = nxt.astimezone(NY)
    assert local.weekday() == 0  # Monday
    assert local.hour == 9 and local.minute == 30


def test_next_agent_run_friday_night_to_monday(cfg: TradingSessionConfig) -> None:
    now = datetime(2026, 9, 18, 20, 0, tzinfo=NY)
    nxt = next_agent_run(now, cfg)
    assert nxt is not None
    local = nxt.astimezone(NY)
    assert local.weekday() == 0
    assert local.hour == 10 and local.minute == 0


def test_utc_input_converted(cfg: TradingSessionConfig) -> None:
    # 14:00 UTC = 10:00 ET during EDT (UTC-4) in September
    now = datetime(2026, 9, 18, 14, 0, tzinfo=ZoneInfo("UTC"))
    assert is_session_open(now, cfg) is True


def test_agent_cron_kwargs(cfg: TradingSessionConfig) -> None:
    kwargs = cfg.agent_cron_kwargs()
    assert kwargs["day_of_week"] == "mon-fri"
    assert kwargs["hour"] == 10
    assert kwargs["minute"] == 0
    assert kwargs["timezone"] == "America/New_York"


def test_discovery_cron_kwargs(cfg: TradingSessionConfig) -> None:
    kwargs = cfg.discovery_cron_kwargs()
    assert kwargs["hour"] == "10-15"
    assert kwargs["minute"] == 0
