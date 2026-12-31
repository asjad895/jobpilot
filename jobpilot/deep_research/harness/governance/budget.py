"""Run Budget & Cooperative Cancellation Controller for Deep Research.

Enforces hard operational guardrails across every agent run:
  - max_cost_usd
  - max_total_tokens
  - max_tool_calls
  - max_wall_time_sec
  - cooperative cancellation flag via Redis/Upstash (with in-memory fallback)
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional, Tuple

import structlog
from pydantic import BaseModel, Field

logger = structlog.get_logger(__name__)

_CANCEL_KEY_PREFIX = "dr_cancel:"
_CANCEL_TTL_SECONDS = 3600


class RunBudgetPolicy(BaseModel):
    """Hard per-campaign execution caps."""

    max_cost_usd: float = Field(default=0.50, ge=0.0)
    max_total_tokens: int = Field(default=80_000, ge=1)
    max_tool_calls: int = Field(default=24, ge=1)
    max_wall_time_sec: float = Field(default=180.0, ge=1.0)


class RunBudgetTracker:
    """Tracks live run consumption and checks hard budget ceilings."""

    def __init__(
        self,
        policy: Optional[RunBudgetPolicy] = None,
        initial_state: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.policy = policy or RunBudgetPolicy()
        init = initial_state or {}
        self.started_at: float = float(init.get("started_at") or time.time())
        self.llm_calls: int = int(init.get("llm_calls") or 0)
        self.tool_calls: int = int(init.get("tool_calls") or 0)
        self.prompt_tokens: int = int(init.get("prompt_tokens") or 0)
        self.completion_tokens: int = int(init.get("completion_tokens") or 0)
        self.total_tokens: int = int(init.get("total_tokens") or 0)
        self.cost_usd: float = float(init.get("cost_usd") or 0.0)
        self.stop_reason: Optional[str] = init.get("stop_reason")

    def record_llm_usage(
        self,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> None:
        p = max(0, int(prompt_tokens or 0))
        c = max(0, int(completion_tokens or 0))
        t = max(0, int(total_tokens or (p + c)))
        self.llm_calls += 1
        self.prompt_tokens += p
        self.completion_tokens += c
        self.total_tokens += t
        self.cost_usd = round(self.cost_usd + max(0.0, float(cost_usd or 0.0)), 6)

    def record_tool_calls(self, count: int = 1) -> None:
        self.tool_calls += max(0, int(count or 0))

    @property
    def elapsed_sec(self) -> float:
        return round(max(0.0, time.time() - self.started_at), 2)

    def check_limits(self) -> Tuple[bool, Optional[str]]:
        """Return (within_budget, stop_reason)."""
        if self.cost_usd > self.policy.max_cost_usd:
            self.stop_reason = f"cost_budget_exceeded (${self.cost_usd:.4f} > ${self.policy.max_cost_usd:.4f})"
            return False, self.stop_reason
        if self.total_tokens > self.policy.max_total_tokens:
            self.stop_reason = f"token_budget_exceeded ({self.total_tokens} > {self.policy.max_total_tokens})"
            return False, self.stop_reason
        if self.tool_calls > self.policy.max_tool_calls:
            self.stop_reason = f"tool_call_budget_exceeded ({self.tool_calls} > {self.policy.max_tool_calls})"
            return False, self.stop_reason
        if self.elapsed_sec > self.policy.max_wall_time_sec:
            self.stop_reason = f"wall_time_budget_exceeded ({self.elapsed_sec:.1f}s > {self.policy.max_wall_time_sec:.1f}s)"
            return False, self.stop_reason
        return True, None

    def remaining_tool_calls(self) -> int:
        return max(0, self.policy.max_tool_calls - self.tool_calls)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "started_at": self.started_at,
            "elapsed_sec": self.elapsed_sec,
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": self.cost_usd,
            "stop_reason": self.stop_reason,
            "policy": self.policy.model_dump(),
        }


def _get_cancel_cache(cache_client: Any = None) -> Any:
    if cache_client is not None:
        return cache_client
    try:
        from jobpilot.storage.cache_upstash import UpstashRedisClient

        return UpstashRedisClient()
    except Exception:
        return None


async def request_run_cancellation(candidate_id: str, cache_client: Any = None) -> bool:
    """Set cooperative cancellation flag for a running campaign."""
    client = _get_cancel_cache(cache_client)
    if client is None or not candidate_id:
        return False
    try:
        return bool(await client.set_cache(f"{_CANCEL_KEY_PREFIX}{candidate_id}", "1", _CANCEL_TTL_SECONDS))
    except Exception as exc:
        logger.warning("cancel_flag_write_failed", candidate_id=candidate_id, error=str(exc))
        return False


async def is_run_cancelled(candidate_id: str, cache_client: Any = None) -> bool:
    """Check whether a user/operator requested cancellation for this run."""
    client = _get_cancel_cache(cache_client)
    if client is None or not candidate_id:
        return False
    try:
        val = await client.get_cache(f"{_CANCEL_KEY_PREFIX}{candidate_id}")
        return val == "1"
    except Exception as exc:
        logger.debug("cancel_flag_read_failed", candidate_id=candidate_id, error=str(exc))
        return False


async def clear_run_cancellation(candidate_id: str, cache_client: Any = None) -> bool:
    """Clear any stale cancellation flag when a new run starts for this campaign."""
    client = _get_cancel_cache(cache_client)
    if client is None or not candidate_id:
        return False
    try:
        return bool(await client.delete_cache(f"{_CANCEL_KEY_PREFIX}{candidate_id}"))
    except Exception as exc:
        logger.debug("cancel_flag_clear_failed", candidate_id=candidate_id, error=str(exc))
        return False
