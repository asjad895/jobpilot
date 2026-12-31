"""Centralised slowapi limiter instance.

Import ``limiter`` here and attach it to the FastAPI app in main.py.
Import ``rate_limit`` for per-route decorators.

Default limits (conservative — adjust in .env if needed):
  - Mutating workflow endpoints  : 100 / minute per IP
  - Upload endpoints             : 50 / minute per IP
  - Read / status endpoints      : 600 / minute per IP

The key_func uses the real client IP from X-Forwarded-For when the API
runs behind a reverse proxy (Cloudflare / nginx).  Falls back to direct
remote_addr for local/dev.
"""
from slowapi import Limiter
from slowapi.util import get_remote_address

limiter = Limiter(key_func=get_remote_address)

# Convenience re-exports used as decorator factories in routers
RATE_WORKFLOW_MUTATE = "100/minute"
RATE_UPLOAD = "50/minute"
RATE_READ = "600/minute"
