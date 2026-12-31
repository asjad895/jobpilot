# Cache Architecture

> **Last updated:** 2026-12-23  
> Reflects `jobpilot/storage/cache_upstash.py`, `jobpilot/storage/events.py`, and current router implementations.

---

## 1. Overview

The caching layer supports **three automatic modes** selected from `UPSTASH_REDIS_URL` / `UPSTASH_REDIS_TOKEN`:
1. **Upstash REST mode** (`*.upstash.io` + token) — HTTPS pipeline API for serverless deployments.
2. **Local / TCP Redis mode** (any non-Upstash `redis://` or `rediss://` DSN, e.g., `redis://localhost:6379`) — reuses the shared pooled `redis.asyncio` client from `storage/events.py` so cache, tool query cache, and `/cancel` flags are **shared between FastAPI and the `arq` worker** with zero Upstash dependency.
3. **In-memory fallback** (no Redis URL configured) — TTL-aware dict for unit tests/CI.

The caching layer sits between the API routers and the Neon Postgres replica,
reducing round-trips to the database on hot read paths and providing
explicit `Cache-Control` headers to browser-level caches for static data.

```
Browser
  │
  ▼
Vite Proxy (dev) / CDN (prod)
  │  ← Cache-Control: public, max-age=3600 (templates)
  ▼
FastAPI Router
  │
  ├── Cache HIT  → return JSON immediately
  │
  └── Cache MISS → Neon Replica read → store in cache → return JSON
                                                ▲
                                    UpstashRedisClient (REST)
                                    In-memory fallback (no creds)
```

---

## 2. Upstash Redis Client

**Module:** `jobpilot/storage/cache_upstash.py`  
**Pattern:** Thread-safe singleton (`__new__` + `threading.Lock`)  
**Transport:** Upstash REST API over HTTPS (`httpx.AsyncClient`, timeout 5 s)  
**Fallback:** TTL-aware in-memory dict (used when `UPSTASH_REDIS_URL` / `UPSTASH_REDIS_TOKEN` are absent)

### Configuration

| Env var | Description |
|---|---|
| `UPSTASH_REDIS_URL` | `rediss://…` or `https://…` Upstash endpoint |
| `UPSTASH_REDIS_TOKEN` | Bearer token for Upstash REST API |

The client derives the HTTPS REST URL automatically from `rediss://` DSNs using
`_derive_rest_url()` so either format is accepted.

### Interface

```python
await cache.get_cache(key)              # → str | None
await cache.set_cache(key, value, ttl)  # → bool
await cache.delete_cache(key)           # → bool
```

All operations are `async` and non-blocking; the in-memory fallback uses a
`threading.Lock` for thread safety within the sync fallback path.

### Future Extensions: Pub/Sub & Locking (Event-Driven Architecture)

In addition to caching, the Upstash Redis instance is also utilized for:

1.  **Live Broadcast (Pub/Sub):**
    *   **Purpose:** Decouples ephemeral telemetry (e.g., token streaming, progress updates) from durable Postgres state. Provides a fast, real-time feel to the UI.
    *   **Pattern:** `arq` workers `PUBLISH` events to `channel:{candidate_id}`. The FastAPI WebSocket endpoint `SUBSCRIBE`s to this channel and relays to the browser.
2.  **Distributed Locking (SETNX):**
    *   **Purpose:** Ensures idempotency for side-effects that cannot be made idempotent via database `UPSERT`s alone (e.g., sending an email via SendGrid).
    *   **Pattern:** Workers use `SET {lock_key} NX EX {timeout}` before triggering the external side-effect.

---

## 3. Cached Endpoints

### `GET /api/agentic_workflow/{candidate_id}/opportunities`

| Property | Value |
|---|---|
| Cache key | `opportunities:{candidate_id}` |
| TTL | **60 seconds** |
| Invalidation | TTL expiry only (short TTL chosen because pipeline adds rows during active scoring) |
| Fallback on miss | Neon replica read via `asyncio.to_thread` |
| Serialisation | `json.dumps` / `json.loads` |

**Flow:**

```
GET /api/agentic_workflow/{id}/opportunities
  │
  ├─ HIT  → return cached JSON array (< 1 ms)
  │
  └─ MISS → DB read (Neon replica)
              → json.dumps result
              → cache.set_cache(key, payload, ttl=60)
              → return JSON array
```

---

### `GET /api/user/settings`

| Property | Value |
|---|---|
| Cache key | `user_settings:default` |
| TTL | **3600 seconds** (1 hour) |
| Invalidation | Explicit `delete_cache` on `PUT /api/user/settings` |
| Fallback on miss | Neon replica read |

---

### `GET /api/templates/email`

| Property | Value |
|---|---|
| Backend cache | None — in-process singleton registry (zero DB involvement) |
| HTTP cache | `Cache-Control: public, max-age=3600` response header |
| Benefit | Browser and CDN edge-cache for one hour; zero server load on repeat visits |

---

## 4. Non-Cached Endpoints

| Endpoint | Reason not cached |
|---|---|
| `GET /health/live` | Liveness probe — must always reflect real process state |
| `GET /health/ready` | Readiness probe — must reflect real dependency state |
| `GET /api/agentic_workflow/{id}/status` | arq job status from Redis — already in-memory |
| `GET /api/agentic_workflow/{id}/threads` | Draft status changes frequently while worker runs; Outreach Hub polls every 4 s |
| All WebSocket endpoints | Streaming — not cacheable |
| All POST/PUT endpoints | Mutating — not cacheable |

---

## 5. In-Memory Fallback

When Upstash credentials are not configured the client falls back to an
in-memory `dict` keyed by cache key.  Each entry stores `{value, expiry}`.
Expired entries are lazily evicted on the next `get_cache` call.

This means **local development works without Redis credentials** at the cost
of cache isolation (multiple worker processes do not share the in-memory cache).

---

## 6. Observability

All cache operations emit `structlog` events:

| Event | Level | Fields |
|---|---|---|
| `cache_hit` | DEBUG | `key`, `backend` |
| `cache_set` | DEBUG | `key`, `ttl`, `backend` |
| `cache_invalidate` | DEBUG | `key`, `backend` |
| `upstash_set_failed` | WARNING | `key`, `error` |
| `upstash_get_failed` | WARNING | `key`, `error` |
| `upstash_del_failed` | WARNING | `key`, `error` |
| `upstash_redis_mode` | INFO/WARNING | `mode`, `endpoint` / `reason` |

---

## 7. Scaling Considerations

| Concern | Current | Recommended next |
|---|---|---|
| Cache stampede on opportunities | Possible (concurrent misses) | Single-flight / lock pattern or longer TTL after pipeline ends |
| Per-user cache isolation | `user_settings:default` is global | Introduce `user_id` into cache key once multi-user auth exists |
| Cache warming | No warming on startup | Pre-warm templates key at startup |
| TTL tuning | Fixed constants in router | Move to config settings for runtime override |
