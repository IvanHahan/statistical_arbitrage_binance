"""US equity regular trading hours helpers (IBKR session gate)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator


def _parse_hhmm(value: str) -> time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Expected HH:MM, got {value!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Invalid time {value!r}")
    return time(hour=hour, minute=minute)


def _parse_hour_range(value: str) -> Tuple[int, int]:
    """Parse ``\"10-15\"`` into inclusive (start_hour, end_hour)."""
    text = value.strip()
    if "-" not in text:
        hour = int(text)
        return hour, hour
    left, right = text.split("-", 1)
    start_h, end_h = int(left.strip()), int(right.strip())
    if not (0 <= start_h <= 23 and 0 <= end_h <= 23):
        raise ValueError(f"Invalid discovery_hours {value!r}")
    if start_h > end_h:
        raise ValueError(f"discovery_hours start > end: {value!r}")
    return start_h, end_h


class TradingSessionConfig(BaseModel):
    """Calendar window for IBKR trading / scheduled work."""

    enabled: bool = False
    timezone: str = "America/New_York"
    # Monday=0 … Sunday=6 (Python ``date.weekday()``).
    weekdays: List[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    open: str = "09:30"
    close: str = "16:00"
    agent_run: str = "10:00"
    discovery_hours: str = "10-15"

    @field_validator("weekdays")
    @classmethod
    def _validate_weekdays(cls, value: List[int]) -> List[int]:
        for day in value:
            if day < 0 or day > 6:
                raise ValueError(f"weekday must be 0–6, got {day}")
        return list(value)

    @field_validator("open", "close", "agent_run")
    @classmethod
    def _validate_hhmm(cls, value: str) -> str:
        _parse_hhmm(value)
        return value

    @field_validator("discovery_hours")
    @classmethod
    def _validate_discovery_hours(cls, value: str) -> str:
        _parse_hour_range(value)
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def open_time(self) -> time:
        return _parse_hhmm(self.open)

    @property
    def close_time(self) -> time:
        return _parse_hhmm(self.close)

    @property
    def agent_run_time(self) -> time:
        return _parse_hhmm(self.agent_run)

    @property
    def discovery_hour_range(self) -> Tuple[int, int]:
        return _parse_hour_range(self.discovery_hours)

    def agent_cron_kwargs(self) -> dict:
        """APScheduler CronTrigger kwargs for daily agent runs inside RTH."""
        run_at = self.agent_run_time
        return {
            "day_of_week": "mon-fri",
            "hour": run_at.hour,
            "minute": run_at.minute,
            "timezone": self.timezone,
        }

    def discovery_cron_kwargs(self) -> dict:
        """APScheduler CronTrigger kwargs for hourly discovery inside RTH."""
        start_h, end_h = self.discovery_hour_range
        if start_h == end_h:
            hour_expr: int | str = start_h
        else:
            hour_expr = f"{start_h}-{end_h}"
        return {
            "day_of_week": "mon-fri",
            "hour": hour_expr,
            "minute": 0,
            "timezone": self.timezone,
        }


def _as_local(now: Optional[datetime], cfg: TradingSessionConfig) -> datetime:
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(cfg.tz)


def is_session_open(
    now: Optional[datetime] = None,
    cfg: Optional[TradingSessionConfig] = None,
) -> bool:
    """Return True when *now* falls inside the configured RTH window."""
    if cfg is None or not cfg.enabled:
        return True
    local = _as_local(now, cfg)
    if local.weekday() not in cfg.weekdays:
        return False
    t = local.time().replace(second=0, microsecond=0)
    return cfg.open_time <= t < cfg.close_time


def next_session_open(
    now: Optional[datetime] = None,
    cfg: Optional[TradingSessionConfig] = None,
) -> Optional[datetime]:
    """Return the next session open as UTC, or None if session gating is off."""
    if cfg is None or not cfg.enabled:
        return None
    local = _as_local(now, cfg)
    open_t = cfg.open_time
    for day_offset in range(0, 8):
        candidate_date: date = local.date() + timedelta(days=day_offset)
        if candidate_date.weekday() not in cfg.weekdays:
            continue
        open_dt = datetime.combine(candidate_date, open_t, tzinfo=cfg.tz)
        if open_dt > local:
            return open_dt.astimezone(timezone.utc)
    return None


def next_agent_run(
    now: Optional[datetime] = None,
    cfg: Optional[TradingSessionConfig] = None,
) -> Optional[datetime]:
    """Next agent cron fire (agent_run on a session weekday) as UTC."""
    if cfg is None or not cfg.enabled:
        return None
    local = _as_local(now, cfg)
    run_t = cfg.agent_run_time
    for day_offset in range(0, 8):
        candidate_date: date = local.date() + timedelta(days=day_offset)
        if candidate_date.weekday() not in cfg.weekdays:
            continue
        run_dt = datetime.combine(candidate_date, run_t, tzinfo=cfg.tz)
        if run_dt > local:
            return run_dt.astimezone(timezone.utc)
    return None


__all__ = [
    "TradingSessionConfig",
    "is_session_open",
    "next_session_open",
    "next_agent_run",
]
