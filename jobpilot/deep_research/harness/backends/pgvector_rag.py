"""Neon pgvector Hybrid RAG backend implementing `RAGBackend`.

Provides tenant-isolated PostgreSQL storage with:
  - Full-text / lexical search (`to_tsvector` + `plainto_tsquery`)
  - Cosine vector similarity search (`pgvector` `<=>` operator)
  - Hard parameterized `user_id` scoping on EVERY query (no string interpolation)
  - Safe DDL helper (`ensure_rag_table_sql()`) for setup/migrations
"""
from __future__ import annotations

import asyncio
from typing import Any, Callable, List, Optional

import structlog
from sqlalchemy import text

from jobpilot.deep_research.harness.tools.rag_tool import RAGDocument

logger = structlog.get_logger(__name__)

_DEFAULT_EMBED_DIM = 1536


def ensure_rag_table_sql(embedding_dim: int = _DEFAULT_EMBED_DIM) -> str:
    """Return idempotent SQL DDL to enable pgvector and create the tenant RAG table."""
    dim = int(embedding_dim)
    if dim < 8 or dim > 8192:
        raise ValueError(f"Unsupported embedding dimension: {dim}")
    return f"""
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS research_rag_documents (
    doc_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    collection TEXT NOT NULL DEFAULT 'jobs',
    title TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    body_text TEXT NOT NULL,
    salary_range TEXT,
    embedding vector({dim}),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_rag_docs_user_collection
    ON research_rag_documents (user_id, collection);

CREATE INDEX IF NOT EXISTS idx_rag_docs_fts
    ON research_rag_documents
    USING GIN (to_tsvector('english', coalesce(title, '') || ' ' || coalesce(company, '') || ' ' || coalesce(body_text, '')));
""".strip()


def _row_to_rag_doc(row: Any) -> RAGDocument:
    mapping = row._mapping if hasattr(row, "_mapping") else row
    return RAGDocument(
        doc_id=str(mapping["doc_id"]),
        user_id=str(mapping["user_id"]),
        collection=str(mapping.get("collection") or "jobs"),
        title=str(mapping.get("title") or ""),
        company=str(mapping.get("company") or ""),
        location=str(mapping.get("location") or ""),
        url=str(mapping.get("url") or ""),
        text=str(mapping.get("body_text") or ""),
        salary_range=mapping.get("salary_range"),
    )


def _format_pgvector(embedding: List[float]) -> str:
    return "[" + ",".join(f"{float(x):.8f}" for x in embedding) + "]"


class NeonPgVectorRAGStore:
    """Production Neon Postgres + pgvector implementation of `RAGBackend`."""

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        self._session_factory = session_factory

    def _get_session(self):
        if self._session_factory is not None:
            return self._session_factory()
        from jobpilot.storage.db_neon import NeonDBClient

        return NeonDBClient().get_primary_session()

    def _run_lexical_sync(
        self, user_id: str, query: str, collection: str, limit: int
    ) -> List[RAGDocument]:
        if not user_id or not query:
            return []
        params: dict[str, Any] = {
            "user_id": str(user_id),
            "query": str(query),
            "limit": max(1, min(int(limit), 100)),
        }
        col_clause = ""
        if collection and collection != "all":
            col_clause = "AND collection = :collection"
            params["collection"] = str(collection)

        sql = text(
            f"""
            SELECT doc_id, user_id, collection, title, company, location, url, body_text, salary_range,
                   ts_rank(
                       to_tsvector('english', coalesce(title, '') || ' ' || coalesce(company, '') || ' ' || coalesce(body_text, '')),
                       plainto_tsquery('english', :query)
                   ) AS rank
            FROM research_rag_documents
            WHERE user_id = :user_id
              {col_clause}
              AND to_tsvector('english', coalesce(title, '') || ' ' || coalesce(company, '') || ' ' || coalesce(body_text, ''))
                  @@ plainto_tsquery('english', :query)
            ORDER BY rank DESC
            LIMIT :limit
            """
        )
        with self._get_session() as session:
            rows = session.exec(sql, params=params).all()
        return [_row_to_rag_doc(r) for r in rows]

    def _run_vector_sync(
        self, user_id: str, embedding: List[float], collection: str, limit: int
    ) -> List[RAGDocument]:
        if not user_id or not embedding:
            return []
        params: dict[str, Any] = {
            "user_id": str(user_id),
            "embedding": _format_pgvector(embedding),
            "limit": max(1, min(int(limit), 100)),
        }
        col_clause = ""
        if collection and collection != "all":
            col_clause = "AND collection = :collection"
            params["collection"] = str(collection)

        sql = text(
            f"""
            SELECT doc_id, user_id, collection, title, company, location, url, body_text, salary_range
            FROM research_rag_documents
            WHERE user_id = :user_id
              {col_clause}
              AND embedding IS NOT NULL
            ORDER BY embedding <=> CAST(:embedding AS vector)
            LIMIT :limit
            """
        )
        with self._get_session() as session:
            rows = session.exec(sql, params=params).all()
        return [_row_to_rag_doc(r) for r in rows]

    async def lexical_search(
        self, user_id: str, query: str, collection: str, limit: int
    ) -> List[RAGDocument]:
        try:
            return await asyncio.to_thread(
                self._run_lexical_sync, user_id, query, collection, limit
            )
        except Exception as exc:
            logger.error("pgvector_lexical_search_failed", user_id=user_id, error=str(exc))
            return []

    async def vector_search(
        self, user_id: str, embedding: List[float], collection: str, limit: int
    ) -> List[RAGDocument]:
        try:
            return await asyncio.to_thread(
                self._run_vector_sync, user_id, embedding, collection, limit
            )
        except Exception as exc:
            logger.error("pgvector_vector_search_failed", user_id=user_id, error=str(exc))
            return []
