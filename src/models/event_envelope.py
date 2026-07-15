"""Envelope model for Redis Streams event-bus messages."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class EventEnvelope(BaseModel):
    """Wire format stored in each Redis Stream entry's ``data`` field."""

    event_id: str
    event_type: str
    emitted_at: datetime
    payload: dict[str, Any] = Field(default_factory=dict)


__all__ = ["EventEnvelope"]
