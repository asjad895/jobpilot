"""Phase v2.6 unit tests — SSRF-safe url_fetch, vision screenshot ingest & input router."""
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "http://localhost:8000/admin",
        "http://127.0.0.1:6379",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.1/router",
        "http://10.0.0.5/internal",
        "http://metadata.google.internal/computeMetadata/v1/",
    ],
)
def test_validate_safe_public_url_blocks_ssrf(bad_url):
    from jobpilot.deep_research.harness.tools.url_fetch import validate_safe_public_url

    with pytest.raises(ValueError):
        validate_safe_public_url(bad_url)


@pytest.mark.unit
def test_extract_clean_text_strips_scripts_and_nav():
    from jobpilot.deep_research.harness.tools.url_fetch import extract_clean_text

    html = (
        "<html><head><title>AI Engineer</title></head>"
        "<body><nav>Home | About</nav><script>evil()</script>"
        "<main><h1>Senior AI Engineer</h1><p>Python and FastAPI required.</p></main>"
        "<footer>Copyright</footer></body></html>"
    )
    title, body = extract_clean_text(html)
    assert title == "AI Engineer"
    assert "Senior AI Engineer" in body
    assert "Python and FastAPI" in body
    assert "evil()" not in body
    assert "Home | About" not in body


@pytest.mark.unit
@pytest.mark.asyncio
async def test_screenshot_ingest_validates_magic_bytes_and_extracts_job():
    from jobpilot.deep_research.harness.tools.vision_ingest import (
        detect_image_mime,
        extract_job_from_screenshot,
    )

    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    assert detect_image_mime(fake_png) == "image/png"
    assert detect_image_mime(b"MZ\x90\x00not-an-image") is None

    with pytest.raises(ValueError, match="Unsupported or invalid image"):
        await extract_job_from_screenshot(b"MZ\x90\x00not-an-image")

    fake_llm = MagicMock()
    fake_llm.process_message = AsyncMock(
        return_value={
            "title": "Founding AI Engineer",
            "company": "PulseAI",
            "location": "Remote",
            "salary_range": "$180k - $210k",
            "description": "Build multi-agent RAG workflows.",
            "skills": ["Python", "LangGraph"],
            "job_url": "https://pulse.example/jobs/1",
        }
    )
    job = await extract_job_from_screenshot(fake_png, llm_client=fake_llm)
    assert job["source"] == "user:screenshot"
    assert job["company"] == "PulseAI"
    assert job["salary_range"] == "$180k - $210k"


@pytest.mark.unit
def test_classify_user_input_routes_all_types():
    from jobpilot.deep_research.harness.tools.input_router import classify_user_input

    fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    assert classify_user_input(text="https://jobs.example/role/1") == "url"
    assert classify_user_input(content_bytes=fake_png) == "image"
    assert classify_user_input(filename="resume_v2.pdf") == "file"
    assert classify_user_input(text="Find remote Python AI roles") == "text"
