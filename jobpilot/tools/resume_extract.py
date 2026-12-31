"""Standalone PDF / Resume text extraction tool (no harness imports).

Safe to reuse from agents, scripts, or workers.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

from pydantic import BaseModel, ConfigDict, Field


class ResumeExtractParams(BaseModel):
    """Strict allowlist schema for LLM calls to `extract_resume`."""

    model_config = ConfigDict(extra="ignore")

    file_path: str = Field(..., min_length=1, max_length=500)


def extract_resume_text(file_path: str, *, max_chars: int = 16_000) -> str:
    """Extract clean text from a PDF file using PyMuPDF (`fitz`)."""
    if not file_path or not os.path.isfile(file_path):
        raise ValueError(f"PDF file not found: {file_path!r}")
    if not file_path.lower().endswith(".pdf"):
        raise ValueError("Only PDF files are supported by extract_resume.")

    import fitz  # PyMuPDF

    parts: List[str] = []
    with fitz.open(file_path) as doc:
        for page in doc:
            parts.append(page.get_text("text") or "")
            if sum(len(p) for p in parts) >= max_chars:
                break

    return "\n".join(parts).strip()[:max_chars]


async def run_resume_extract(file_path: str) -> List[Dict[str, Any]]:
    """Async tool entrypoint returning an EvidenceLedger-compatible record."""
    text = extract_resume_text(file_path)
    return [
        {
            "title": os.path.basename(file_path),
            "company": "User Upload",
            "location": "",
            "description": text,
            "job_url": "",
            "source": "user:resume_pdf",
        }
    ]
