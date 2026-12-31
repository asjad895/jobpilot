"""Shared OOP / SOLID contracts (Protocols) for the Deep Research harness.

Layers depend on these abstractions (Dependency Inversion Principle) so tools,
policy engines, evidence stores, and retrieval backends can be swapped or
extended without modifying orchestrators (Open/Closed Principle).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol, Tuple, runtime_checkable


@runtime_checkable
class CacheBackend(Protocol):
    """Minimal async key-value cache contract for ToolRegistry."""

    async def get_cache(self, key: str) -> Optional[str]: ...
    async def set_cache(self, key: str, value: str, ttl: int = 3600) -> None: ...


@runtime_checkable
class PolicyEnforcer(Protocol):
    """Contract for Policy Enforcement Points (PEP-2 / PEP-3 / PEP-4)."""

    def check_and_transform_tool_call(
        self, tool_name: str, raw_params: Dict[str, Any]
    ) -> Tuple[bool, Dict[str, Any], List[Any]]: ...

    def filter_results(
        self, jobs: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], List[Any]]: ...

    def planner_guidance_text(self) -> str: ...


@runtime_checkable
class RAGStoreBackend(Protocol):
    """Swappable retrieval backend contract (pgvector, Qdrant, Chroma, etc.)."""

    async def search(
        self, query: str, *, limit: int = 10, filters: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]: ...


@runtime_checkable
class EvidenceStore(Protocol):
    """Contract for provenance tracking and citation verification."""

    def add_records(self, records: List[Dict[str, Any]], *, tool_name: str) -> List[Dict[str, Any]]: ...
    def to_list(self) -> List[Dict[str, Any]]: ...
