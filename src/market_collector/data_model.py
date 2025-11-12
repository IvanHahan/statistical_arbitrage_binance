from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional


@dataclass
class CollectorMetrics:
    """Metrics for collector health and performance."""

    total_ticks_received: int = 0
    total_ticks_stored: int = 0
    total_anomalies_detected: int = 0
    last_update_timestamp: Optional[datetime] = None
    last_update_ms: int = 0  # Milliseconds since last update
    connection_state: str = "disconnected"  # disconnected, connecting, connected, error
    uptime_seconds: float = 0.0
    data_completeness_percent: float = 0.0


@dataclass
class ValidationResult:
    """Result of data validation."""

    is_valid: bool
    anomalies: List[str]
    quality_flags: Dict[str, bool]
