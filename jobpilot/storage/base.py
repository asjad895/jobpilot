from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

class BaseDBClient(ABC):
    """Abstract base class for Database interactions. Follows Abstract pattern."""
    
    @abstractmethod
    async def connect(self):
        pass

    @abstractmethod
    async def disconnect(self):
        pass

    @abstractmethod
    async def save_profile(self, candidate_id: str, profile_data: Dict[str, Any]) -> bool:
        pass

    @abstractmethod
    async def get_profile(self, candidate_id: str) -> Optional[Dict[str, Any]]:
        pass

class BaseCacheClient(ABC):
    """Abstract base class for Caching interactions."""

    @abstractmethod
    async def set_cache(self, key: str, value: str, ttl: int = 86400) -> bool:
        pass

    @abstractmethod
    async def get_cache(self, key: str) -> Optional[str]:
        pass

class BaseStorageClient(ABC):
    """Abstract base class for Object Storage (e.g. S3, R2)."""
    
    @abstractmethod
    def generate_presigned_url(self, file_name: str, expiration: int = 3600) -> str:
        pass
