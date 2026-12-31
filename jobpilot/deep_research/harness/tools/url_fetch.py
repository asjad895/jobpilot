"""Harness adapter wrapping the standalone `jobpilot.tools.url_fetch` tool."""
from jobpilot.tools.url_fetch import (
    URLFetchParams,
    URLFetchTool,
    extract_clean_text,
    register_url_fetch_tool,
    validate_safe_public_url,
)

__all__ = [
    "URLFetchParams",
    "URLFetchTool",
    "extract_clean_text",
    "register_url_fetch_tool",
    "validate_safe_public_url",
]
