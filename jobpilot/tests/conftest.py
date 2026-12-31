"""Shared pytest fixtures and markers.

Markers:
  unit        — always runs, no external services required
  integration — requires real credentials; skipped automatically when absent
"""
import os
import sys
import pytest

# Apply the Windows SelectorEventLoop policy before any asyncio code runs.
# psycopg (async Postgres driver) cannot use the ProactorEventLoop that pytest
# defaults to on Windows.
if sys.platform == "win32":
    import asyncio
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def pytest_configure(config):
    config.addinivalue_line("markers", "unit: fast unit tests, no external services")
    config.addinivalue_line(
        "markers",
        "integration: requires real Neon/Gemini/Upstash credentials",
    )


@pytest.fixture(autouse=True)
def _skip_integration_without_creds(request):
    """Auto-skip integration tests when required env-vars are missing."""
    if request.node.get_closest_marker("integration"):
        missing = []
        for var in ("NEON_DATABASE_URL", "GEMINI_API_KEY"):
            val = os.getenv(var, "")
            # The default SQLite fallback in config counts as "not set"
            if not val or val.startswith("sqlite"):
                missing.append(var)
        if missing:
            pytest.skip(f"Integration creds missing: {', '.join(missing)}")
