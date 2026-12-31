"""Harness adapter registering `jobpilot.tools.resume_extract` into ToolRegistry."""
from __future__ import annotations

from typing import Any, Dict, List

from jobpilot.deep_research.harness.tools.registry import ToolRegistry, ToolSpec
from jobpilot.tools.resume_extract import (
    ResumeExtractParams,
    extract_resume_text,
    run_resume_extract,
)


def register_resume_extract_tool(registry: ToolRegistry) -> None:
    """Register `extract_resume` into `ToolRegistry`."""

    async def _handler(params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return await run_resume_extract(file_path=params["file_path"])

    registry.register(
        ToolSpec(
            name="extract_resume",
            description="Extract text from a user-uploaded PDF resume or document for profile extraction or matching",
            params_model=ResumeExtractParams,
            handler=_handler,
            source_kind="native",
            timeout_seconds=15.0,
            cache_ttl_seconds=0,
            user_friendly_label="resume PDF",
        )
    )


__all__ = [
    "ResumeExtractParams",
    "extract_resume_text",
    "register_resume_extract_tool",
    "run_resume_extract",
]
