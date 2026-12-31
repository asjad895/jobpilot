"""Unified Tool Registry with validation, circuit breaker, timeouts & caching.

Replaces hardcoded `if/elif` tool branching in `scraper.py` and creates the
single extension point for:
  - Native job-search tools (`jobspy`, `exa`, `yc`)
  - Future MCP servers (Phase 2)
  - Future Hybrid RAG search tools (Phase 2)
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Type

import structlog
from pydantic import BaseModel

from jobpilot.deep_research.guardrails import (
    ExaQueryParams,
    JobSpyQueryParams,
    PRIVILEGED_TOOL_PARAMS,
    YCQueryParams,
)

logger = structlog.get_logger(__name__)

ToolHandler = Callable[[Dict[str, Any]], Awaitable[List[Dict[str, Any]]]]


@dataclass
class CircuitBreaker:
    """Simple per-tool circuit breaker to isolate flaky/blocked backends."""

    failure_threshold: int = 3
    cooldown_seconds: float = 60.0
    _failure_count: int = 0
    _opened_at: Optional[float] = None

    def is_open(self) -> bool:
        if self._opened_at is None:
            return False
        if (time.monotonic() - self._opened_at) >= self.cooldown_seconds:
            # Half-open: allow next probe call
            self._opened_at = None
            self._failure_count = 0
            return False
        return True

    def record_success(self) -> None:
        self._failure_count = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self._failure_count += 1
        if self._failure_count >= self.failure_threshold:
            self._opened_at = time.monotonic()


@dataclass
class ToolSpec:
    """Declarative metadata + execution policy for a registered research tool."""

    name: str
    description: str
    params_model: Type[BaseModel]
    handler: ToolHandler
    source_kind: str = "native"  # native | mcp | rag
    timeout_seconds: float = 35.0
    cache_ttl_seconds: int = 600  # 10 min default query cache
    user_friendly_label: str = "job board search"
    breaker: CircuitBreaker = field(default_factory=CircuitBreaker)


@dataclass
class ToolExecutionResult:
    """Structured result emitted by ToolRegistry.execute()."""

    tool_name: str
    ok: bool
    items: List[Dict[str, Any]] = field(default_factory=list)
    cached: bool = False
    latency_ms: float = 0.0
    error: Optional[str] = None
    blocked_params: List[str] = field(default_factory=list)
    policy_decisions: List[Dict[str, Any]] = field(default_factory=list)


def _query_cache_key(tool_name: str, validated_params: Dict[str, Any]) -> str:
    canonical = json.dumps(validated_params, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(f"{tool_name}:{canonical}".encode("utf-8")).hexdigest()[:24]
    return f"dr_tool_cache:{tool_name}:{digest}"


class ToolRegistry:
    """Central registry enforcing schema, policy, caching, timeout & breakers."""

    def __init__(self, cache_client: Any = None) -> None:
        self._tools: Dict[str, ToolSpec] = {}
        self._cache = cache_client

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def list_tools(self) -> List[ToolSpec]:
        return list(self._tools.values())

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(name)

    async def execute(
        self,
        tool_name: str,
        raw_params: Dict[str, Any],
        *,
        use_cache: bool = True,
        policy_engine: Any = None,
    ) -> ToolExecutionResult:
        spec = self._tools.get(tool_name)
        if spec is None:
            logger.warning("tool_registry_unknown_tool", tool=tool_name)
            return ToolExecutionResult(
                tool_name=str(tool_name),
                ok=False,
                error=f"Unknown tool: {tool_name}",
            )

        if not isinstance(raw_params, dict):
            return ToolExecutionResult(
                tool_name=tool_name,
                ok=False,
                error="Tool parameters must be a JSON object",
            )

        policy_decisions: List[Dict[str, Any]] = []
        effective_params = raw_params

        # 0. PEP-3 Policy authorization & parameter clamping (if engine supplied)
        if policy_engine is not None:
            allowed, transformed, pe_decisions = policy_engine.check_and_transform_tool_call(
                tool_name, raw_params
            )
            policy_decisions.extend(d.model_dump() for d in pe_decisions)
            if not allowed:
                reason = pe_decisions[0].reason if pe_decisions else "Blocked by policy"
                return ToolExecutionResult(
                    tool_name=tool_name,
                    ok=False,
                    error=reason,
                    policy_decisions=policy_decisions,
                )
            effective_params = transformed

        # 1. Record & drop privileged params if LLM attempted to inject them
        blocked = sorted(PRIVILEGED_TOOL_PARAMS.intersection(raw_params.keys()))
        if blocked:
            logger.warning("tool_registry_blocked_privileged_params", tool=tool_name, dropped=blocked)

        # 2. Strict Pydantic validation
        try:
            validated = spec.params_model.model_validate(effective_params).model_dump(exclude_none=True)
        except Exception as exc:
            logger.warning("tool_registry_validation_failed", tool=tool_name, error=str(exc))
            return ToolExecutionResult(
                tool_name=tool_name,
                ok=False,
                error=f"Invalid parameters: {exc}",
                blocked_params=blocked,
                policy_decisions=policy_decisions,
            )

        # 3. Circuit breaker check
        if spec.breaker.is_open():
            logger.warning("tool_registry_circuit_open", tool=tool_name)
            return ToolExecutionResult(
                tool_name=tool_name,
                ok=False,
                error=f"Circuit breaker open for {tool_name}",
                blocked_params=blocked,
            )

        # 4. Short-TTL query cache lookup
        cache_key = _query_cache_key(tool_name, validated)
        if use_cache and self._cache is not None and spec.cache_ttl_seconds > 0:
            try:
                cached_raw = await self._cache.get_cache(cache_key)
                if cached_raw:
                    cached_items = json.loads(cached_raw)
                    if isinstance(cached_items, list):
                        if policy_engine is not None:
                            cached_items, post_decisions = policy_engine.filter_results(cached_items)
                            policy_decisions.extend(d.model_dump() for d in post_decisions)
                        return ToolExecutionResult(
                            tool_name=tool_name,
                            ok=True,
                            items=cached_items,
                            cached=True,
                            blocked_params=blocked,
                            policy_decisions=policy_decisions,
                        )
            except Exception as exc:
                logger.debug("tool_registry_cache_read_error", tool=tool_name, error=str(exc))

        # 5. Execute with hard timeout
        started = time.monotonic()
        try:
            items = await asyncio.wait_for(
                spec.handler(validated),
                timeout=spec.timeout_seconds,
            )
            elapsed_ms = (time.monotonic() - started) * 1000.0
            if not isinstance(items, list):
                items = []
            spec.breaker.record_success()

            if use_cache and self._cache is not None and spec.cache_ttl_seconds > 0 and items:
                try:
                    await self._cache.set_cache(cache_key, json.dumps(items), spec.cache_ttl_seconds)
                except Exception as exc:
                    logger.debug("tool_registry_cache_write_error", tool=tool_name, error=str(exc))

            if policy_engine is not None:
                items, post_decisions = policy_engine.filter_results(items)
                policy_decisions.extend(d.model_dump() for d in post_decisions)

            return ToolExecutionResult(
                tool_name=tool_name,
                ok=True,
                items=items,
                cached=False,
                latency_ms=round(elapsed_ms, 1),
                blocked_params=blocked,
                policy_decisions=policy_decisions,
            )
        except asyncio.TimeoutError:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            spec.breaker.record_failure()
            logger.warning("tool_registry_timeout", tool=tool_name, timeout=spec.timeout_seconds)
            return ToolExecutionResult(
                tool_name=tool_name,
                ok=False,
                latency_ms=round(elapsed_ms, 1),
                error=f"Tool {tool_name} timed out after {spec.timeout_seconds}s",
                blocked_params=blocked,
            )
        except Exception as exc:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            spec.breaker.record_failure()
            logger.error("tool_registry_execution_error", tool=tool_name, error=str(exc))
            return ToolExecutionResult(
                tool_name=tool_name,
                ok=False,
                latency_ms=round(elapsed_ms, 1),
                error=str(exc),
                blocked_params=blocked,
            )


def build_default_registry(
    *,
    jobspy_tool: Any = None,
    exa_tool: Any = None,
    yc_tool: Any = None,
    cache_client: Any = None,
) -> ToolRegistry:
    """Create the default Deep Research ToolRegistry (JobSpy + Exa + YC)."""
    from jobpilot.core.config import get_settings
    from jobpilot.tools.exa_search import ExaSearchTool
    from jobpilot.tools.jobspy_search import JobSpySearchTool
    from jobpilot.tools.yc_search import YCSearchTool

    cfg = get_settings()
    jobspy = jobspy_tool or JobSpySearchTool()
    exa = exa_tool or ExaSearchTool(api_key=cfg.EXA_API_KEY or "")
    yc = yc_tool or YCSearchTool()

    if cache_client is None:
        try:
            from jobpilot.storage.cache_upstash import UpstashRedisClient

            cache_client = UpstashRedisClient()
        except Exception:
            cache_client = None

    registry = ToolRegistry(cache_client=cache_client)

    async def _run_jobspy(params: Dict[str, Any]) -> List[Dict[str, Any]]:
        p = dict(params)
        search_term = p.pop("search_term")
        location = p.pop("location", "Remote")
        country = p.pop("country", "usa")
        return await jobspy.search(keywords=search_term, location=location, country=country, **p)

    async def _run_exa(params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return await exa.search(query=params["query"], limit=params.get("limit", 5))

    async def _run_yc(params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return await yc.search(keywords=params["keywords"], limit=params.get("limit", 5))

    registry.register(
        ToolSpec(
            name="jobspy",
            description="Mainstream job board search (LinkedIn, Indeed, Glassdoor, Naukri)",
            params_model=JobSpyQueryParams,
            handler=_run_jobspy,
            source_kind="native",
            timeout_seconds=35.0,
            cache_ttl_seconds=600,
            user_friendly_label="mainstream job boards",
        )
    )
    registry.register(
        ToolSpec(
            name="exa",
            description="Semantic web search for hidden-gem and startup job postings",
            params_model=ExaQueryParams,
            handler=_run_exa,
            source_kind="native",
            timeout_seconds=25.0,
            cache_ttl_seconds=600,
            user_friendly_label="semantic startup search",
        )
    )
    registry.register(
        ToolSpec(
            name="yc",
            description="YCombinator Work at a Startup listings",
            params_model=YCQueryParams,
            handler=_run_yc,
            source_kind="native",
            timeout_seconds=15.0,
            cache_ttl_seconds=900,
            user_friendly_label="YC startup boards",
        )
    )
    return registry
