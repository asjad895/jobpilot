import os
import threading
from sqlmodel import create_engine, Session, SQLModel
from jobpilot.core.config import ConfigManager
from jobpilot.schema.models import (  # noqa: F401 — ensure all tables registered
    User,
    CandidateProfile,
    AgentCampaign,
    SourcedOpportunity,
    OutreachThread,
)

class NeonDBClient:
    """Singleton pattern for managing Neon DB Primary (Write) and Replica (Read) connections."""
    _instance = None
    _lock = threading.Lock()
    
    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    instance = super(NeonDBClient, cls).__new__(cls)
                    instance._initialize()
                    cls._instance = instance
        return cls._instance
        
    def _initialize(self):
        config = ConfigManager()
        # Primary is used for writes (INSERT/UPDATE/DELETE)
        primary_url = config.NEON_DATABASE_URL
        if primary_url.startswith("postgresql://"):
            primary_url = primary_url.replace("postgresql://", "postgresql+psycopg://", 1)
            
        # Replica is used for reads (SELECT). Fallback to primary if not set.
        replica_url = os.getenv("NEON_REPLICA_URL", primary_url)
        if replica_url.startswith("postgresql://"):
            replica_url = replica_url.replace("postgresql://", "postgresql+psycopg://", 1)

        # pool_pre_ping: discard stale connections after Neon scale-to-zero / idle timeout
        engine_kwargs = {"pool_pre_ping": True}

        self.primary_engine = create_engine(primary_url, **engine_kwargs)
        self.replica_engine = create_engine(replica_url, **engine_kwargs)
        
        # Auto-create tables for the schema (development only, use Alembic for prod)
        try:
            SQLModel.metadata.create_all(self.primary_engine)
            self._ensure_schema_patches()
        except Exception as e:
            print(f"Failed to create tables: {e}")

    def _ensure_schema_patches(self) -> None:
        """Additive column patches for existing Neon tables (create_all won't ALTER)."""
        from sqlalchemy import text

        statements = [
            "ALTER TABLE agentcampaign ADD COLUMN IF NOT EXISTS market_analysis_report TEXT",
        ]
        try:
            with self.primary_engine.begin() as conn:
                for stmt in statements:
                    conn.execute(text(stmt))
        except Exception as e:
            print(f"Schema patch skipped/failed: {e}")
        
    def get_primary_session(self):
        """Returns a session for writing data."""
        return Session(self.primary_engine)
        
    def get_replica_session(self):
        """Returns a session for reading data."""
        return Session(self.replica_engine)
