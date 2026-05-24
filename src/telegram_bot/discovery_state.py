"""In-memory state management for the multi-step discovery flow."""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from src.pair_discovery.models import DiscoveredPair


@dataclass
class DiscoverySession:
    chat_id: int
    step: str  # "idle", "universe", "lookback", "scanning", "selecting", "done"
    universe: Optional[List[str]] = None
    lookback_days: Optional[int] = None
    results: List[DiscoveredPair] = field(default_factory=list)
    selected_pairs: set = field(default_factory=set)  # indices of selected pairs
    auto_select: bool = False
    strategy_name: str = "pairs_strategy"


class DiscoveryState:
    """In-memory store for discovery sessions per chat."""

    _sessions: Dict[int, DiscoverySession] = {}

    @classmethod
    def get(cls, chat_id: int) -> Optional[DiscoverySession]:
        return cls._sessions.get(chat_id)

    @classmethod
    def create(cls, chat_id: int) -> DiscoverySession:
        session = DiscoverySession(chat_id=chat_id, step="idle")
        cls._sessions[chat_id] = session
        return session

    @classmethod
    def clear(cls, chat_id: int) -> None:
        cls._sessions.pop(chat_id, None)
