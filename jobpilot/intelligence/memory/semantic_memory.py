import structlog
from typing import Optional, List, Dict, Any
from enum import Enum
import asyncio
import os

try:
    from context_builder import ContextBuilder, MemoryConfig, StorageConfig
    from context_builder.memory.base import MemoryType, Memory, MemoryQuery, RankedMemory
    HAS_CONTEXT_BUILDER = True
except ImportError:
    HAS_CONTEXT_BUILDER = False
    class MemoryType(Enum):
        pass

logger = structlog.get_logger(__name__)

class JobPilotMemoryModule(Enum):
    """Custom modules for JobPilot."""
    SWIPE_PREFERENCES = "swipe_preferences"
    PLANNER_FEEDBACK = "planner_feedback"
    EMAIL_FEEDBACK = "email_feedback"
    CAMPAIGN_SUMMARY = "campaign_summary"
    
    def get_memory_type(self) -> MemoryType:
        """Map JobPilot modules to Experiture MemoryTypes."""
        if self == self.SWIPE_PREFERENCES:
            return MemoryType.PATTERN_LEARNING
        elif self == self.PLANNER_FEEDBACK or self == self.EMAIL_FEEDBACK:
            return MemoryType.USER_PREFERENCE
        elif self == self.CAMPAIGN_SUMMARY:
            return MemoryType.SESSION_SUMMARY
        return MemoryType.ENTITY_REFERENCE

class SemanticMemoryManager:
    """Independent module wrapping experiture-context for JobPilot."""
    
    def __init__(self, db_path: str = ".jobpilot_memories.db"):
        self.db_path = db_path
        self._builder = None
        self._initialized = False
        self._missing_pkg_warned = False

    async def initialize(self):
        """Initialize the experiture-context builder."""
        if not HAS_CONTEXT_BUILDER:
            if not self._missing_pkg_warned:
                self._missing_pkg_warned = True
                logger.warning("experiture-context not installed; semantic memory disabled.")
            return
            
        if self._initialized:
            return
            
        try:
            # We only use the Memory part of the builder, not Storage (since LangGraph handles short-term)
            db_url = os.getenv("DATABASE_URL") or ""
            use_pg = db_url.startswith(("postgres://", "postgresql://", "postgresql+psycopg://"))
            pg_dsn = db_url.replace("postgresql+psycopg://", "postgresql://", 1) if use_pg else self.db_path
            backend = "postgres" if use_pg else "sqlite"

            memory_config = MemoryConfig(
                db_path=pg_dsn,
                table_name="jobpilot_semantic_memories",
                max_memories=5000,
                memory_backend=backend,
                use_embeddings=True, # Uses sentence-transformers locally
                retrieval_method="semantic"
            )
            
            # Dummy storage config since we don't use it directly
            storage_config = StorageConfig(
                db_path=":memory:", 
                table_name="dummy_conversations"
            )
            
            self._builder = ContextBuilder(storage_config, memory_config)
            await self._builder.initialize()
            self._initialized = True
            logger.info("SemanticMemoryManager initialized successfully.")
        except Exception as e:
            logger.error("Failed to initialize SemanticMemoryManager", error=str(e))
            
    async def save_memory(self, user_id: str, content: str, module: JobPilotMemoryModule, metadata: Dict[str, Any] = None):
        """Save a new memory to the semantic database."""
        await self.initialize()
        if not self._initialized:
            return
            
        import uuid
        from datetime import datetime
        
        # Merge module name into metadata and prepend to content for better semantic isolation
        meta = metadata or {}
        meta["jobpilot_module"] = module.value
        enhanced_content = f"[{module.value.upper()}] {content}"
        
        memory = Memory(
            memory_id=str(uuid.uuid4()),
            user_id=str(user_id),
            session_id=None,
            content=enhanced_content,
            memory_type=module.get_memory_type(),
            relevance_score=1.0,
            embedding=None, # Will be generated automatically by the manager
            timestamp=datetime.now(),
            metadata=meta
        )
        
        await self._builder.memory.store_memory(memory)
        logger.info(f"Saved {module.value} memory", user_id=user_id, memory_id=memory.memory_id)

    async def retrieve_relevant_memories(self, user_id: str, query: str, module: JobPilotMemoryModule, limit: int = 3) -> List[str]:
        """Retrieve the top N most relevant memories for a specific module."""
        await self.initialize()
        if not self._initialized:
            return []
            
        # Enhance query with module context to guide the embedding similarity
        enhanced_query = f"[{module.value.upper()}] {query}"
            
        mq = MemoryQuery(
            query_text=enhanced_query,
            user_id=str(user_id),
            memory_types=[module.get_memory_type()],
            limit=limit * 2, # Fetch more to filter post-retrieval
            min_relevance=0.1
        )
        
        try:
            ranked_memories = await self._builder.memory.retrieve_memories(mq)
            
            # Filter strictly by our metadata module tag
            filtered = []
            for rm in ranked_memories:
                if rm.memory.metadata.get("jobpilot_module") == module.value:
                    # Strip the tag before returning to the prompt
                    clean_content = rm.memory.content.replace(f"[{module.value.upper()}] ", "")
                    filtered.append(clean_content)
                    if len(filtered) == limit:
                        break
                        
            return filtered
        except Exception as e:
            logger.error("Failed to retrieve semantic memories", error=str(e), user_id=user_id)
            return []
