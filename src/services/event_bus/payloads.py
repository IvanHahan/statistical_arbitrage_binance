"""Parse event-bus envelope payloads into domain objects."""

from __future__ import annotations

import json
from typing import cast

from src.domain import Position, Signal, TelegramNotification, TickData


def parse_tick_data(raw: dict) -> TickData:
    """Parse a bus envelope into :class:`TickData`."""
    return TickData(**json.loads(raw["data"]))


def parse_position(raw: dict) -> Position:
    """Parse a bus envelope into :class:`Position`."""
    return Position(**json.loads(raw["data"]))


def parse_signal(raw: dict) -> Signal:
    """Parse a bus envelope into :class:`Signal`."""
    return Signal(**json.loads(raw["data"]))


def parse_telegram_notification(raw: dict) -> TelegramNotification:
    """Parse a bus envelope into :class:`TelegramNotification`."""
    return TelegramNotification(**json.loads(raw["data"]))


def parse_json_data(raw: dict) -> dict:
    """Parse a bus envelope as a plain JSON dict."""
    return cast(dict, json.loads(raw["data"]))


__all__ = [
    "parse_json_data",
    "parse_position",
    "parse_signal",
    "parse_telegram_notification",
    "parse_tick_data",
]
