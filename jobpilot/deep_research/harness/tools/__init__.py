"""Tools layer: registry, native/multimodal tools, MCP adapter, and RAG tool."""
from jobpilot.deep_research.harness.tools.input_router import InputKind, classify_user_input
from jobpilot.deep_research.harness.tools.registry import ToolRegistry, ToolSpec
from jobpilot.deep_research.harness.tools.url_fetch import (
    URLFetchParams,
    URLFetchTool,
    extract_clean_text,
    register_url_fetch_tool,
    validate_safe_public_url,
)
from jobpilot.deep_research.harness.tools.vision_ingest import (
    detect_image_mime,
    extract_job_from_screenshot,
)

__all__ = [
    "InputKind",
    "ToolRegistry",
    "ToolSpec",
    "URLFetchParams",
    "URLFetchTool",
    "classify_user_input",
    "detect_image_mime",
    "extract_clean_text",
    "extract_job_from_screenshot",
    "register_url_fetch_tool",
    "validate_safe_public_url",
]
