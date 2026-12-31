"""VLM factory — Gemini multimodal client for resume PDF OCR.

The file upload (blocking SDK call) and the inference call are both
wrapped in asyncio.wait_for with generous timeouts so a slow or
hanging Gemini Files API call never stalls the LangGraph node
indefinitely.  Cleanup of the uploaded file is always attempted in a
finally block.
"""
import asyncio
import os
from abc import ABC, abstractmethod

import structlog
from google import genai
from google.genai import types

logger = structlog.get_logger(__name__)

_UPLOAD_TIMEOUT = 60.0   # seconds — large PDFs can be slow to upload
_INFER_TIMEOUT = 90.0    # seconds — VLM inference on dense PDFs


class BaseVLMClient(ABC):
    """Abstract base class for VLM (Multimodal) interactions."""

    @abstractmethod
    async def process_multimodal(self, file_path: str, system_prompt: str) -> str:
        """Process a PDF/image file together with a text prompt."""
        pass


class GeminiVLMClient(BaseVLMClient):
    def __init__(self, api_key: str) -> None:
        self.client = genai.Client(api_key=api_key)

    async def process_multimodal(self, file_path: str, system_prompt: str) -> str:
        logger.info("vlm_upload_start", file_path=file_path)

        # Blocking SDK upload → thread pool with timeout
        uploaded_file = await asyncio.wait_for(
            asyncio.to_thread(self.client.files.upload, file=file_path),
            timeout=_UPLOAD_TIMEOUT,
        )

        logger.info("vlm_inference_start", model="gemini-2.0-flash")
        try:
            response = await asyncio.wait_for(
                self.client.aio.models.generate_content(
                    model="gemini-2.0-flash",
                    contents=[
                        uploaded_file,
                        "Please extract all text and structure from this document as markdown.",
                    ],
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt
                    ),
                ),
                timeout=_INFER_TIMEOUT,
            )
            return response.text
        except asyncio.TimeoutError:
            logger.error("vlm_inference_timeout", timeout=_INFER_TIMEOUT)
            raise
        finally:
            logger.info("vlm_cleanup_start", file_name=uploaded_file.name)
            try:
                await asyncio.to_thread(
                    self.client.files.delete, name=uploaded_file.name
                )
            except Exception as cleanup_err:
                logger.warning(
                    "vlm_cleanup_failed",
                    file_name=uploaded_file.name,
                    error=str(cleanup_err),
                )


class VLMFactory:
    """Factory to instantiate the appropriate VLM client."""

    @staticmethod
    def get_client(provider: str, **kwargs) -> BaseVLMClient:
        if provider.lower() == "gemini":
            from jobpilot.core.config import get_settings

            api_key = (
                kwargs.get("api_key")
                or get_settings().GEMINI_API_KEY
                or os.getenv("GEMINI_API_KEY")
            )
            return GeminiVLMClient(api_key=api_key)
        raise ValueError(f"Unknown VLM provider: {provider}")
