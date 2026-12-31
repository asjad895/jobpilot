"""Telemetry schema for Event-Driven Pub/Sub broadcasting."""
from enum import Enum
from typing import Any, Dict
from pydantic import BaseModel, Field
from datetime import datetime, timezone
import uuid

class EventType(str, Enum):
    LOG = "log"
    TOKEN_DELTA = "token_delta"
    NODE_STATUS = "node_status"
    TOOL_CALL = "tool_call"

class AgentTelemetryPayload(BaseModel):
    """Strict JSON schema for all Redis Pub/Sub events."""
    event_type: EventType
    node_name: str = Field(..., description="E.g. PARALLEL_SCRAPER_NODE or SEARCH_PLANNER_NODE")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    event_id: str = Field(
        default_factory=lambda: str(uuid.uuid4()), 
        description="Unique UUID for event deduplication in UI"
    )
    payload: Dict[str, Any] = Field(
        default_factory=dict, 
        description="Should contain 'message' and metadata dict 'data'"
    )
