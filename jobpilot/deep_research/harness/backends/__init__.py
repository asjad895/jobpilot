"""Swappable retrieval/storage backends for the Deep Research harness."""
from jobpilot.deep_research.harness.backends.pgvector_rag import NeonPgVectorRAGStore

__all__ = ["NeonPgVectorRAGStore"]
