"""Base strategy interface and common data structures."""

from abc import abstractmethod
from enum import Enum
from typing import Any, Dict, Optional

from src.domain import Signal, TickData
from src.streams.listeners import TickListener
from src.utils.logging import logger


class PauseLevel(str, Enum):
    """How aggressively the strategy is allowed to act on ticks.

    Orthogonal to ``is_listening``: the consumer keeps running in all
    values. ``is_listening=False`` is the existing "completely shut"
    path handled by ``stop_listening()``.

    See ADR-014 for the binding decisions.
    """

    NONE = "none"  # default; full operation (entries + exits + accumulation)
    ENTRIES = "entries"  # block new positions; exits + accumulation
    ENTRIES_AND_EXITS = "entries_and_exits"  # passive; accumulation only


_PAUSE_LABELS: Dict[PauseLevel, str] = {
    PauseLevel.NONE: "Full",
    PauseLevel.ENTRIES: "Entries paused",
    PauseLevel.ENTRIES_AND_EXITS: "Entries+exits paused",
}


class BaseStrategy(TickListener):
    strategy_name: str
    is_listening: bool = False

    def __init__(
        self,
        strategy_name: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        if strategy_name is not None:
            self.strategy_name = strategy_name
        # Pause level (ADR-014 D1): orthogonal to is_listening; gates
        # the decision paths in the strategy's process method. The
        # consumer keeps running in all non-NONE values so the price
        # trackers keep accumulating.
        self.pause_level: PauseLevel = PauseLevel.NONE
        # Derived booleans for hot-path gating.
        self._entries_paused: bool = False
        self._exits_paused: bool = False

    @abstractmethod
    async def process(self) -> Optional[Signal]:
        pass

    @abstractmethod
    async def on_tick(self, tick: TickData) -> None:
        pass

    @abstractmethod
    def validate_signal(self, signal: Signal) -> bool:
        return True

    def start_listening(self) -> None:
        """Reset pause level to NONE (ADR-014 D1).

        "start" means "full operation"; the operator picks a
        partial-pause level via :meth:`set_pause_level` after start
        if they want one. Subclasses that override this method should
        call ``super().start_listening()`` first.
        """
        self.pause_level = PauseLevel.NONE
        self._entries_paused = False
        self._exits_paused = False

    def stop_listening(self) -> None:
        pass

    # ------------------------------------------------------------------
    # Pause-level API (ADR-014 D1)
    # ------------------------------------------------------------------

    def set_pause_level(self, level: PauseLevel) -> None:
        """Set the pause level (ADR-014 D1).

        Updates the derived ``_entries_paused`` / ``_exits_paused``
        booleans used by hot-path gating. The consumer is unaffected:
        it keeps running in all ``PauseLevel`` values, so price
        trackers keep accumulating. See ADR-014 D2 for the "consumer
        stays running" rationale.
        """
        if not isinstance(level, PauseLevel):
            raise TypeError(
                f"pause_level must be a PauseLevel enum member, "
                f"got {type(level).__name__}"
            )
        previous = self.pause_level
        self.pause_level = level
        self._entries_paused = level in (
            PauseLevel.ENTRIES,
            PauseLevel.ENTRIES_AND_EXITS,
        )
        self._exits_paused = level == PauseLevel.ENTRIES_AND_EXITS
        if previous != level:
            logger.info(
                f"{self.strategy_name} pause_level: "
                f"{_PAUSE_LABELS[previous]} → {_PAUSE_LABELS[level]}"
            )

    def pause_entries(self) -> None:
        """Convenience wrapper: ``set_pause_level(PauseLevel.ENTRIES)``."""
        self.set_pause_level(PauseLevel.ENTRIES)

    def pause_entries_and_exits(self) -> None:
        """Convenience wrapper: ``set_pause_level(PauseLevel.ENTRIES_AND_EXITS)``."""
        self.set_pause_level(PauseLevel.ENTRIES_AND_EXITS)

    def resume(self) -> None:
        """Convenience wrapper: ``set_pause_level(PauseLevel.NONE)`` (back to full)."""
        self.set_pause_level(PauseLevel.NONE)

    def load_historical_data(self, ticks_histories: Dict[str, Any]) -> None:
        pass
