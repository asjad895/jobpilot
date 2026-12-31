"""MCP (Model Context Protocol) Client Adapter for Deep Research ToolRegistry.

Wraps external MCP tools (e.g., Crunchbase, GitHub, ATS APIs, Notion, custom
company-research servers) behind JobPilot's existing ToolRegistry so they
automatically inherit:
  - Strict Pydantic input validation & privileged-param stripping
  - Explicit per-server tool allowlists (default-deny)
  - Per-tool timeouts, circuit breakers, and short-TTL query caching
  - Normalized output schema compatible with EvidenceLedger
  - Tenant `user_id` scoping passed out-of-band (never from LLM JSON)
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, FrozenSet, List, Optional

import structlog
from pydantic import BaseModel, ConfigDict, Field, field_validator

from jobpilot.deep_research.guardrails import (
    MAX_QUERY_CHARS,
    MAX_RESULTS_PER_QUERY,
    sanitize_untrusted_text,
)
from jobpilot.deep_research.harness.tools.registry import ToolRegistry, ToolSpec

logger = structlog.get_logger(__name__)

# Async callable matching MCP ClientSession.call_tool(name, arguments)
MCPCaller = Callable[[str, Dict[str, Any]], Awaitable[Any]]


class MCPServerConfig(BaseModel):
    """Declarative policy for connecting an external MCP server."""

    server_name: str = Field(..., min_length=1, max_length=60)
    allowed_tools: FrozenSet[str] = Field(default_factory=frozenset)
    timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    cache_ttl_seconds: int = Field(default=600, ge=0, le=86_400)
    user_friendly_label: str = Field(default="external research source", max_length=80)


class MCPToolParams(BaseModel):
    """Bounded, sanitized input schema for LLM calls to MCP tools."""

    model_config = ConfigDict(extra="ignore")

    query: str = Field(..., min_length=1, max_length=MAX_QUERY_CHARS)
    limit: int = Field(default=5, ge=1, le=MAX_RESULTS_PER_QUERY)

    @field_validator("query", mode="before")
    @classmethod
    def _clean_query(cls, v: Any) -> str:
        return sanitize_untrusted_text(v, max_chars=MAX_QUERY_CHARS).strip()


def normalize_mcp_result(raw_result: Any, server_name: str, tool_name: str) -> List[Dict[str, Any]]:
    """Convert arbitrary MCP tool responses into EvidenceLedger-ready dicts."""
    items: List[Dict[str, Any]] = []
    candidates: List[Any] = []

    if isinstance(raw_result, list):
        candidates = raw_result
    elif isinstance(raw_result, dict):
        if isinstance(raw_result.get("results"), list):
            candidates = raw_result["results"]
        elif isinstance(raw_result.get("items"), list):
            candidates = raw_result["items"]
        elif isinstance(raw_result.get("content"), list):
            candidates = raw_result["content"]
        else:
            candidates = [raw_result]
    elif hasattr(raw_result, "content"):
        # Standard MCP CallToolResult object
        candidates = list(getattr(raw_result, "content") or [])

    source_tag = f"mcp:{server_name}:{tool_name}"
    for entry in candidates:
        if isinstance(entry, dict):
            text = entry.get("description") or entry.get("text") or entry.get("snippet") or ""
            url = entry.get("job_url") or entry.get("url") or ""
            title = entry.get("title") or entry.get("name") or f"{server_name} result"
            company = entry.get("company") or server_name
            location = entry.get("location") or ""
            salary = entry.get("salary_range") or entry.get("salary")
        else:
            # MCP TextContent-like object
            text = getattr(entry, "text", str(entry))
            url = getattr(entry, "url", "")
            title = f"{server_name} insight"
            company = server_name
            location = ""
            salary = None

        row: Dict[str, Any] = {
            "title": sanitize_untrusted_text(title, 160),
            "company": sanitize_untrusted_text(company, 120),
            "location": sanitize_untrusted_text(location, 120),
            "description": sanitize_untrusted_text(text, 1000),
            "job_url": sanitize_untrusted_text(url, 500),
            "source": source_tag,
        }
        if salary:
            row["salary_range"] = sanitize_untrusted_text(salary, 80)
        items.append(row)

    return items


class MCPToolAdapter:
    """Secure adapter bridging an MCP server session into ToolRegistry."""

    def __init__(
        self,
        config: MCPServerConfig,
        caller: MCPCaller,
        *,
        tenant_user_id: Optional[str] = None,
    ) -> None:
        self.config = config
        self._caller = caller
        self._tenant_user_id = tenant_user_id

    async def invoke(self, tool_name: str, validated_params: Dict[str, Any]) -> List[Dict[str, Any]]:
        if tool_name not in self.config.allowed_tools:
            raise PermissionError(
                f"MCP tool '{tool_name}' is not allowlisted for server '{self.config.server_name}'"
            )

        args = dict(validated_params)
        if self._tenant_user_id:
            # Pass tenant scope server-side (LLM JSON cannot override extra='ignore')
            args["_tenant_user_id"] = self._tenant_user_id

        raw = await self._caller(tool_name, args)
        return normalize_mcp_result(raw, self.config.server_name, tool_name)


def register_mcp_tools(
    registry: ToolRegistry,
    config: MCPServerConfig,
    caller: MCPCaller,
    *,
    tenant_user_id: Optional[str] = None,
    params_model: type[BaseModel] = MCPToolParams,
) -> List[str]:
    """Register all allowlisted tools from an MCP server into `registry`.

    Returns the list of registered tool names (`mcp:<server>:<tool>`).
    """
    adapter = MCPToolAdapter(config, caller, tenant_user_id=tenant_user_id)
    registered: List[str] = []

    for tool_name in sorted(config.allowed_tools):
        full_name = f"mcp:{config.server_name}:{tool_name}"

        def _make_handler(tname: str):
            async def _handler(params: Dict[str, Any]) -> List[Dict[str, Any]]:
                return await adapter.invoke(tname, params)
            return _handler

        registry.register(
            ToolSpec(
                name=full_name,
                description=f"MCP tool '{tool_name}' on server '{config.server_name}'",
                params_model=params_model,
                handler=_make_handler(tool_name),
                source_kind="mcp",
                timeout_seconds=config.timeout_seconds,
                cache_ttl_seconds=config.cache_ttl_seconds,
                user_friendly_label=config.user_friendly_label,
            )
        )
        registered.append(full_name)
        logger.info("mcp_tool_registered", tool=full_name, server=config.server_name)

    return registered


def load_mcp_configs_from_env(raw_json: Optional[str] = None) -> List[MCPServerConfig]:
    """Parse declarative MCP server configs from `MCP_SERVERS_JSON`.

    Example env value:
        [{"server_name": "github", "allowed_tools": ["search_repos"], "user_friendly_label": "GitHub projects"}]
    """
    import json

    if raw_json is None:
        from jobpilot.core.config import get_settings

        raw_json = get_settings().MCP_SERVERS_JSON

    text_val = (raw_json or "").strip()
    if not text_val:
        return []

    try:
        parsed = json.loads(text_val)
    except json.JSONDecodeError as exc:
        logger.warning("mcp_servers_json_invalid", error=str(exc))
        return []

    if not isinstance(parsed, list):
        logger.warning("mcp_servers_json_not_list")
        return []

    configs: List[MCPServerConfig] = []
    for entry in parsed:
        try:
            configs.append(MCPServerConfig.model_validate(entry))
        except Exception as exc:
            logger.warning("mcp_server_config_skipped", error=str(exc))
    return configs
