from datetime import datetime
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field


class APIRequest(BaseModel):
    """Metadata for an API request."""

    method: str
    params: Dict[str, Any]
    timestamp: datetime = Field(default_factory=datetime.utcnow)


class APIResponse(BaseModel):
    """Standardized API response format."""

    success: bool
    data: Optional[Any] = None  # Can be dict, list, or other types
    error: Optional[Dict[str, Any]] = None
    latency_ms: float
    timestamp: datetime = Field(default_factory=datetime.utcnow)
