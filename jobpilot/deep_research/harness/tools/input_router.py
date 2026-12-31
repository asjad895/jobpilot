"""Unified Input Router (v2.6) — classifies user URL / Image / File / Text inputs."""
from __future__ import annotations

import re
from typing import Literal, Optional

from jobpilot.deep_research.harness.tools.vision_ingest import detect_image_mime

InputKind = Literal["url", "image", "file", "text"]

_URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
_FILE_EXTS = (".pdf", ".docx", ".txt", ".md")


def classify_user_input(
    *,
    text: Optional[str] = None,
    filename: Optional[str] = None,
    content_bytes: Optional[bytes] = None,
) -> InputKind:
    """Detect whether the user dropped a URL, screenshot image, document, or free text."""
    if content_bytes and detect_image_mime(content_bytes) is not None:
        return "image"

    if filename:
        low = filename.strip().lower()
        if low.endswith(_IMAGE_EXTS):
            return "image"
        if low.endswith(_FILE_EXTS):
            return "file"

    if text and _URL_RE.match(text.strip()):
        return "url"

    return "text"
