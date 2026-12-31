import os
import warnings
from functools import lru_cache
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(BASE_DIR, ".env")


class Settings(BaseSettings):
    """Application configuration loaded from environment variables / .env file.

    All secrets must be set via environment variables in production.
    Sensible defaults are provided for local development only.
    """

    # ── LLM ──────────────────────────────────────────────────────────────────
    LLM_PROVIDER: str = "litellm"  # litellm (default) | openai | gemini
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4.1-mini"
    GEMINI_API_KEY: str = ""
    EXA_API_KEY: str = ""
    VLM_OFF: bool = True          # Set to False in prod to enable VLM OCR
    LITELLM_MODELS: str = ""      # Optional comma-separated model list for LiteLLMRouter
    LITELLM_FAST_MODELS: str = ""       # Tier: planner, evaluator, gap detector
    LITELLM_RESEARCHER_MODELS: str = "" # Tier: v2 parallel sub-agents
    LITELLM_SYNTHESIS_MODELS: str = ""  # Tier: final cited report & outreach
    DEEP_RESEARCH_STRATEGY: str = "static"  # static | hybrid | dynamic
    LANGFUSE_ENABLED: bool = False  # Enable opt-in Langfuse callbacks in LiteLLMClient
    RAG_BACKEND: str = "memory"   # memory | pgvector
    MCP_SERVERS_JSON: str = ""    # Optional JSON list of MCPServerConfig entries

    # ── API Security & Auth ──────────────────────────────────────────────────
    # Must be set to a strong random secret in production.
    # Leave empty only for local dev without auth enforcement.
    API_TOKEN: str = ""
    JWT_SECRET: str = ""          # Signing key for HS256 user JWTs (set in prod!)
    JWT_EXPIRE_MINUTES: int = 1440  # 24 hours
    AUTH_REQUIRED: bool = False   # Set True in prod to require JWT on protected routes

    # ── Database ─────────────────────────────────────────────────────────────
    NEON_DATABASE_URL: str = ""   # Required in production — no SQLite fallback
    NEON_REPLICA_URL: str = ""    # Optional read replica; falls back to primary

    # ── CORS ─────────────────────────────────────────────────────────────────
    # Comma-separated list of allowed origins.
    # Defaults to local dev; override in production via environment variable.
    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"

    # ── Cache / Queue ─────────────────────────────────────────────────────────
    UPSTASH_REDIS_URL: str = ""
    UPSTASH_REDIS_TOKEN: str = ""

    # ── Storage ───────────────────────────────────────────────────────────────
    R2_ACCOUNT_ID: str = ""
    R2_ACCESS_KEY_ID: str = ""
    R2_SECRET_ACCESS_KEY: str = ""
    R2_BUCKET_NAME: str = ""

    # ── Demo / Dev ───────────────────────────────────────────────────────────
    # Path to a sample PDF used by the /start_demo endpoint (dev only).
    # Set DEMO_RESUME_PATH in .env to point to any local PDF.
    # The endpoint is disabled in production when this is empty.
    DEMO_RESUME_PATH: str = ""

    # ── Checkpoint Cleanup ────────────────────────────────────────────────────
    # LangGraph checkpoint rows older than this many days (for COMPLETED campaigns)
    # are pruned by scripts/cleanup_checkpoints.py.
    # Set to 0 to disable auto-cleanup. Default: 30 days.
    CHECKPOINT_TTL_DAYS: int = 30

    # ── Feature Flags ────────────────────────────────────────────────────────
    USE_DEEP_RESEARCH_AGENTS: bool = True

    model_config = SettingsConfigDict(
        env_file=ENV_PATH,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("NEON_DATABASE_URL", "NEON_REPLICA_URL", mode="before")
    @classmethod
    def strip_url_quotes(cls, v: str) -> str:
        """Strip surrounding quotes that some .env editors add around values."""
        if isinstance(v, str):
            return v.strip("\"'")
        return v

    @model_validator(mode="after")
    def _warn_on_insecure_defaults(self) -> "Settings":
        """Emit clear warnings when security-critical settings are missing."""
        env = os.getenv("APP_ENV", "development").lower()

        if not self.NEON_DATABASE_URL:
            if env == "production":
                raise ValueError(
                    "NEON_DATABASE_URL must be set in production. "
                    "Add it to your environment variables."
                )
            warnings.warn(
                "NEON_DATABASE_URL is not set. "
                "The application will fail on any DB operation. "
                "Set it in your .env file.",
                stacklevel=2,
            )

        if not self.API_TOKEN:
            warnings.warn(
                "API_TOKEN is not set. All mutating endpoints are unprotected. "
                "Set a strong random secret in your .env file for production.",
                stacklevel=2,
            )

        if not self.UPSTASH_REDIS_URL:
            warnings.warn(
                "UPSTASH_REDIS_URL is not set. "
                "Caching will use in-memory fallback and the arq worker will not function.",
                stacklevel=2,
            )

        return self

    @property
    def cors_origins_list(self) -> list[str]:
        """Return CORS_ORIGINS as a parsed list."""
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def effective_replica_url(self) -> str:
        """Return the replica URL, falling back to primary if not configured."""
        return self.NEON_REPLICA_URL or self.NEON_DATABASE_URL


@lru_cache
def get_settings() -> Settings:
    """Return the cached Settings singleton (FastAPI-recommended pattern)."""
    return Settings()


# Backward compatibility alias
class ConfigManager:
    def __new__(cls):
        return get_settings()
