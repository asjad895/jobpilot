"""Cross-platform event-loop compatibility shim.

Import this at the very top of any entrypoint (API or worker) that runs on Windows
so psycopg (Postgres async driver) gets the SelectorEventLoop it requires.
"""
import sys


def apply_windows_selector_loop() -> None:
    """Monkeypatch the Windows event-loop policy before any asyncio code runs."""
    if sys.platform == "win32":
        import asyncio

        asyncio.DefaultEventLoopPolicy = asyncio.WindowsSelectorEventLoopPolicy  # type: ignore[attr-defined]
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
