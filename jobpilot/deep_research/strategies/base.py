"""Strategy protocol and Sub-Agent contracts for Deep Research v2.

Every strategy runs strictly on top of the P0–P3 harness (`ToolRegistry`,
`PolicyEngine`, `RunBudgetTracker`, `EvidenceLedger`, `LiteLLMClient`).
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from jobpilot.core.state import CandidateState
from jobpilot.deep_research.harness.governance.budget import RunBudgetTracker
from jobpilot.deep_research.harness.governance.policy import EffectivePolicy
from jobpilot.deep_research.harness.tools.registry import ToolRegistry

SubAgentRole = Literal[
    "role_finder",
    "company_intel",
    "salary_benchmarker",
    "interview_prep",
]


class SubAgentTask(BaseModel):
    """Guided delegation contract passed from Lead Orchestrator to a sub-agent."""

    task_id: str = Field(..., min_length=1, max_length=64)
    role: SubAgentRole
    objective: str = Field(..., min_length=1, max_length=600)
    output_format: str = Field(
        default="Compressed factual summary (<300 tokens), source_ids[], remaining_gaps[]"
    )
    allowed_tools: List[str] = Field(default_factory=list)
    task_boundaries: str = Field(default="", max_length=400)
    max_tool_calls: int = Field(default=4, ge=1, le=20)
    max_wall_time_sec: float = Field(default=30.0, ge=1.0, le=120.0)
    model_tier: Literal["fast", "researcher"] = "researcher"


class SubAgentResult(BaseModel):
    """Lightweight artifact-handoff result returned by a sub-agent to Lead."""

    task_id: str
    role: str
    summary: str = Field(..., max_length=2000)
    source_ids: List[str] = Field(default_factory=list)
    discovered_jobs: List[Dict[str, Any]] = Field(default_factory=list)
    remaining_gaps: List[str] = Field(default_factory=list)
    tool_calls_used: int = 0
    cost_usd: float = 0.0
    error: Optional[str] = None


@runtime_checkable
class ResearchStrategy(Protocol):
    """Common interface implemented by static, hybrid, and dynamic strategies."""

    name: str

    async def execute(
        self,
        state: CandidateState,
        *,
        registry: ToolRegistry,
        policy: EffectivePolicy,
        budget: RunBudgetTracker,
    ) -> CandidateState: ...
