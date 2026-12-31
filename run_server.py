import sys
import asyncio

if sys.platform == "win32":
    # Force asyncio to use SelectorEventLoop instead of ProactorEventLoop on Windows.
    # Psycopg's async database driver requires SelectorEventLoop on Windows.
    asyncio.WindowsProactorEventLoopPolicy = asyncio.WindowsSelectorEventLoopPolicy
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "jobpilot.api.main:app",
        host="0.0.0.0",
        port=8000,
        reload=True
    )
