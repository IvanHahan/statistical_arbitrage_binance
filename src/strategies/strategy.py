"""Strategy protocol — operator identity orthogonal to Service / Job (ADR-025)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import UTC, datetime
from typing import Dict

RUNNING_MODE_FULL = "full"
RUNNING_MODE_EXIT_ONLY = "exit_only"

_RUNNING_MODE_LABELS: Dict[str, str] = {
    RUNNING_MODE_FULL: "Full",
    RUNNING_MODE_EXIT_ONLY: "Exit only",
}


def running_mode_label(mode: str) -> str:
    """Human-readable label for a running-mode string."""
    return _RUNNING_MODE_LABELS.get(mode, str(mode))


class Strategy(ABC):
    """Operator-facing trading policy identity (arming + modes).

    Hosted either as a :class:`~src.strategies.continuous_strategy.ContinuousStrategy`
    Service or as a :class:`~src.strategies.job_strategy.JobStrategy`.
    """

    @property
    @abstractmethod
    def strategy_name(self) -> str:
        """Stable instance name (YAML key / Telegram id)."""

    @property
    @abstractmethod
    def is_running(self) -> bool:
        """True when armed (full or exit-only)."""

    @property
    @abstractmethod
    def can_open_positions(self) -> bool:
        """True when new entries are allowed (full mode)."""

    @property
    @abstractmethod
    def running_mode(self) -> str:
        """``full``, ``exit_only``, or ``stopped``."""

    @abstractmethod
    def start_listening(self) -> None:
        """Arm full mode (Telegram Start)."""

    @abstractmethod
    def stop_listening(self) -> None:
        """Fully shut (Telegram Shut)."""

    @abstractmethod
    def run_full(self) -> None:
        """Switch to full mode while already running."""

    @abstractmethod
    def run_exit_only(self) -> None:
        """Switch to exit-only mode while already running."""


class ArmingState:
    """Standalone Full / Exit-only / Stopped state for non-Service hosts."""

    def __init__(self) -> None:
        self._mode = "stopped"
        self._started_at: datetime | None = None

    @property
    def is_running(self) -> bool:
        return self._mode in (RUNNING_MODE_FULL, RUNNING_MODE_EXIT_ONLY)

    @property
    def can_open_positions(self) -> bool:
        return self._mode == RUNNING_MODE_FULL

    @property
    def can_close_positions(self) -> bool:
        return self.is_running

    @property
    def running_mode(self) -> str:
        return self._mode

    @property
    def started_at(self) -> datetime | None:
        return self._started_at

    def mark_running_full(self) -> None:
        self._mode = RUNNING_MODE_FULL
        if self._started_at is None:
            self._started_at = datetime.now(UTC)

    def mark_running_exit_only(self) -> None:
        self._mode = RUNNING_MODE_EXIT_ONLY
        if self._started_at is None:
            self._started_at = datetime.now(UTC)

    def mark_stopped(self) -> None:
        self._mode = "stopped"


__all__ = [
    "RUNNING_MODE_EXIT_ONLY",
    "RUNNING_MODE_FULL",
    "ArmingState",
    "Strategy",
    "running_mode_label",
]
