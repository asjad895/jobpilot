"""Tenant-Isolated Hybrid RAG Search Tool (BM25/Keyword + Vector + RRF).

Replaces the local SQLite `.jobpilot_memories.db` pattern with a pluggable
enterprise retrieval interface ready for Neon `pgvector`:
  - Strict tenant scoping (`user_id` enforced on every query — zero cross-user leakage)
  - Hybrid dense-vector + lexical scoring fused via Reciprocal Rank Fusion (RRF)
  - Returns normalized dicts compatible with EvidenceLedger (`source="rag:<col>"`)
  - Includes an `InMemoryHybridRAGStore` for deterministic unit/eval testing
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from jobpilot.deep_research.guardrails import (
    MAX_QUERY_CHARS,
    sanitize_untrusted_text,
)
from jobpilot.deep_research.harness.tools.registry import ToolRegistry, ToolSpec

_TOKEN_RE = re.compile(r"[a-z0-9_+#.-]+", re.IGNORECASE)
_RRF_K = 60

RAGCollection = Literal["jobs", "company_briefs", "interview_notes", "all"]


class RAGQueryParams(BaseModel):
    """Strict allowlist schema for LLM calls to the Hybrid RAG search tool."""

    model_config = ConfigDict(extra="ignore")

    query: str = Field(..., min_length=1, max_length=MAX_QUERY_CHARS)
    limit: int = Field(default=5, ge=1, le=20)
    collection: RAGCollection = "all"
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)

    @field_validator("query", mode="before")
    @classmethod
    def _clean_query(cls, v: Any) -> str:
        return sanitize_untrusted_text(v, max_chars=MAX_QUERY_CHARS).strip()


class RAGDocument(BaseModel):
    """Tenant-scoped document indexed in the Hybrid RAG store."""

    doc_id: str
    user_id: str
    collection: str = "jobs"
    title: str
    company: str = ""
    location: str = ""
    url: str = ""
    text: str
    embedding: Optional[List[float]] = None
    salary_range: Optional[str] = None


class RAGBackend(Protocol):
    """Backend protocol (implement with Neon pgvector in production)."""

    async def lexical_search(
        self, user_id: str, query: str, collection: str, limit: int
    ) -> List[RAGDocument]: ...

    async def vector_search(
        self, user_id: str, embedding: List[float], collection: str, limit: int
    ) -> List[RAGDocument]: ...


def _cosine_similarity(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def reciprocal_rank_fusion(
    ranked_lists: List[List[RAGDocument]],
    *,
    k: int = _RRF_K,
    limit: int = 5,
) -> List[tuple[RAGDocument, float]]:
    """Combine multiple ranked document lists via Reciprocal Rank Fusion."""
    scores: Dict[str, float] = defaultdict(float)
    docs_by_id: Dict[str, RAGDocument] = {}

    for lst in ranked_lists:
        for rank, doc in enumerate(lst, start=1):
            scores[doc.doc_id] += 1.0 / (k + rank)
            docs_by_id[doc.doc_id] = doc

    ordered = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    return [(docs_by_id[doc_id], round(score, 6)) for doc_id, score in ordered[:limit]]


class InMemoryHybridRAGStore:
    """Deterministic tenant-isolated hybrid store for local dev & unit/eval tests."""

    def __init__(self, documents: Optional[List[RAGDocument]] = None) -> None:
        self._docs: List[RAGDocument] = list(documents or [])

    def add(self, doc: RAGDocument) -> None:
        self._docs.append(doc)

    def _filter_scope(self, user_id: str, collection: str) -> List[RAGDocument]:
        # Hard tenant isolation filter: only return docs owned by user_id
        return [
            d
            for d in self._docs
            if d.user_id == user_id and (collection == "all" or d.collection == collection)
        ]

    async def lexical_search(
        self, user_id: str, query: str, collection: str, limit: int
    ) -> List[RAGDocument]:
        q_tokens = {t.lower() for t in _TOKEN_RE.findall(query or "")}
        if not q_tokens:
            return []
        scored: List[tuple[int, RAGDocument]] = []
        for doc in self._filter_scope(user_id, collection):
            d_tokens = {t.lower() for t in _TOKEN_RE.findall(f"{doc.title} {doc.company} {doc.text}")}
            overlap = len(q_tokens & d_tokens)
            if overlap > 0:
                scored.append((overlap, doc))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [doc for _, doc in scored[:limit]]

    async def vector_search(
        self, user_id: str, embedding: List[float], collection: str, limit: int
    ) -> List[RAGDocument]:
        if not embedding:
            return []
        scored: List[tuple[float, RAGDocument]] = []
        for doc in self._filter_scope(user_id, collection):
            if doc.embedding:
                sim = _cosine_similarity(embedding, doc.embedding)
                if sim > 0.0:
                    scored.append((sim, doc))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [doc for _, doc in scored[:limit]]


Embedder = Callable[[str], Awaitable[List[float]]]


class HybridRAGSearchTool:
    """Tenant-scoped Hybrid RAG search tool ready for ToolRegistry."""

    def __init__(
        self,
        backend: RAGBackend,
        *,
        tenant_user_id: str,
        embedder: Optional[Embedder] = None,
    ) -> None:
        if not tenant_user_id or not str(tenant_user_id).strip():
            raise ValueError("HybridRAGSearchTool requires a non-empty tenant_user_id")
        self._backend = backend
        self._tenant_user_id = str(tenant_user_id).strip()
        self._embedder = embedder

    async def search(
        self,
        query: str,
        limit: int = 5,
        collection: str = "all",
        min_score: float = 0.0,
    ) -> List[Dict[str, Any]]:
        fetch_k = max(limit * 2, 10)
        lex_hits = await self._backend.lexical_search(
            self._tenant_user_id, query, collection, fetch_k
        )
        ranked_lists = [lex_hits]

        if self._embedder is not None:
            q_emb = await self._embedder(query)
            vec_hits = await self._backend.vector_search(
                self._tenant_user_id, q_emb, collection, fetch_k
            )
            ranked_lists.append(vec_hits)

        fused = reciprocal_rank_fusion(ranked_lists, limit=limit)
        results: List[Dict[str, Any]] = []
        for doc, score in fused:
            if score < min_score:
                continue
            row: Dict[str, Any] = {
                "title": sanitize_untrusted_text(doc.title, 160),
                "company": sanitize_untrusted_text(doc.company or "Internal Knowledge", 120),
                "location": sanitize_untrusted_text(doc.location, 120),
                "description": sanitize_untrusted_text(doc.text, 1000),
                "job_url": sanitize_untrusted_text(doc.url, 500),
                "source": f"rag:{doc.collection}",
                "rag_score": score,
            }
            if doc.salary_range:
                row["salary_range"] = sanitize_untrusted_text(doc.salary_range, 80)
            results.append(row)
        return results


def register_rag_tool(
    registry: ToolRegistry,
    rag_tool: HybridRAGSearchTool,
    *,
    tool_name: str = "rag_search",
) -> None:
    """Register the Hybrid RAG search tool into `registry`."""

    async def _handler(params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return await rag_tool.search(
            query=params["query"],
            limit=params.get("limit", 5),
            collection=params.get("collection", "all"),
            min_score=params.get("min_score", 0.0),
        )

    registry.register(
        ToolSpec(
            name=tool_name,
            description="Tenant-isolated hybrid RAG search over past jobs, company briefs, and interview notes",
            params_model=RAGQueryParams,
            handler=_handler,
            source_kind="rag",
            timeout_seconds=10.0,
            cache_ttl_seconds=120,
            user_friendly_label="your saved research & job history",
        )
    )
