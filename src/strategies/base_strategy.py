"""Base strategy interface — a :class:`~src.services.service.Service` subclass.

``TickListener`` is an **opt-in** mixin for market-driven strategies
(Trend / LLM / Basket). Event-driven strategies (e.g. AgentStrategy)
subclass :class:`BaseStrategy` only (ADR-020 D4).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import UTC, datetime
from typing import Any, Dict, Optional, Set

from src.domain import Signal, TickData
from src.services.service import Service, make_service_state
from src.utils.logging import logger

StrategyState = make_service_state(
    "StrategyState",
    "RUNNING_FULL",
    "RUNNING_EXIT_ONLY",
    running=None,
)

RUNNING_MODE_FULL = "full"
RUNNING_MODE_EXIT_ONLY = "exit_only"

_RUNNING_MODE_LABELS: Dict[str, str] = {
    RUNNING_MODE_FULL: "Full",
    RUNNING_MODE_EXIT_ONLY: "Exit only",
}


def running_mode_label(mode: str) -> str:
    """Human-readable label for a running-mode string."""
    return _RUNNING_MODE_LABELS.get(mode, str(mode))


class TickListener(ABC):
    """Mixin for components that consume parsed :class:`TickData`.

    Used by Trend / LLM / Basket strategies and by
    :class:`~src.services.position_monitor_service.PositionMonitorService`.
    Not part of :class:`BaseStrategy` (ADR-020 D4).
    """

    @property
    @abstractmethod
    def symbols(self) -> Set[str]:
        """Symbols this listener wants tick data for."""
        ...

    async def on_tick(self, tick: TickData) -> None:
        """Called with a parsed tick. Override to handle ticks."""
        pass


class BaseStrategy(Service):
    """Common strategy contract with service lifecycle and running modes.

    While active, a strategy is in one of two running states:

    - ``RUNNING_FULL`` — may open and close positions.
    - ``RUNNING_EXIT_ONLY`` — may close positions only.

    ``STOPPED`` is the fully shut path handled by
    :meth:`stop_listening` / disarm helpers.

    Tick-driven strategies also inherit :class:`TickListener`.
    """

    strategy_name: str
    State = StrategyState
    _running_states = frozenset(
        {
            StrategyState.RUNNING_FULL,
            StrategyState.RUNNING_EXIT_ONLY,
        }
    )

    def __init__(
        self,
        strategy_name: Optional[str] = None,
        *,
        service_id: Optional[str] = None,
        service_name: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        resolved_name = strategy_name or getattr(self.__class__, "strategy_name", None)
        if not resolved_name:
            raise ValueError("strategy_name is required")
        self.strategy_name = resolved_name
        sid = service_id or resolved_name
        display = service_name or f"Strategy ({resolved_name})"
        Service.__init__(self, service_id=sid, name=display, manually_started=True)

    @property
    def running_mode(self) -> str:
        """``full``, ``exit_only``, or ``stopped``."""
        if self._state == self.State.RUNNING_FULL:
            return RUNNING_MODE_FULL
        if self._state == self.State.RUNNING_EXIT_ONLY:
            return RUNNING_MODE_EXIT_ONLY
        return "stopped"

    @property
    def can_open_positions(self) -> bool:
        """Whether the strategy may open new positions."""
        return self._state == self.State.RUNNING_FULL

    @property
    def can_close_positions(self) -> bool:
        """Whether the strategy may close existing positions."""
        return self._state in self._active_running_states()

    async def process(self) -> Optional[Signal]:
        """Optional sync hook; tick-driven strategies may override."""
        return None

    def validate_signal(self, signal: Signal) -> bool:
        return True

    async def should_start(self) -> bool:
        """Demand-driven services (e.g. basket) override to gate arming."""
        return False

    async def on_start(self) -> None:
        """Default no-op; event-bus strategies override."""

    async def on_stop(self) -> None:
        """Default no-op; event-bus strategies override."""

    def start_listening(self) -> None:
        """Start in full (entries + exits) mode."""
        self._mark_running_full()

    def stop_listening(self) -> None:
        """Stop the strategy (operator shut)."""
        self._mark_stopped()

    def run_full(self) -> None:
        """Switch to full mode (entries + exits) while running."""
        if not self.is_running:
            return
        previous = self.running_mode
        self._mark_running_full()
        if previous != RUNNING_MODE_FULL:
            logger.info(f"{self.strategy_name} running mode: Full")

    def run_exit_only(self) -> None:
        """Switch to exit-only mode while running."""
        if not self.is_running:
            return
        previous = self.running_mode
        self._mark_running_exit_only()
        if previous != RUNNING_MODE_EXIT_ONLY:
            logger.info(f"{self.strategy_name} running mode: Exit only")

    def _mark_running(self) -> None:
        self._mark_running_full()

    def _mark_running_full(self) -> None:
        self._state = self.State.RUNNING_FULL
        if self._started_at is None:
            self._started_at = datetime.now(UTC)

    def _mark_running_exit_only(self) -> None:
        self._state = self.State.RUNNING_EXIT_ONLY
        if self._started_at is None:
            self._started_at = datetime.now(UTC)

    def load_historical_data(self, ticks_histories: Dict[str, Any]) -> None:
        pass


__all__ = [
    "RUNNING_MODE_EXIT_ONLY",
    "RUNNING_MODE_FULL",
    "BaseStrategy",
    "StrategyState",
    "TickListener",
    "running_mode_label",
]
