"""Harness adapter wrapping the standalone `jobpilot.tools.vision_ingest` tool."""
from jobpilot.tools.vision_ingest import (
    detect_image_mime,
    extract_job_from_screenshot,
)

__all__ = [
    "detect_image_mime",
    "extract_job_from_screenshot",
]
