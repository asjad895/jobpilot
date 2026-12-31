"""LLM factory — LiteLLM (default) with legacy OpenAI and Gemini adapters.

Every call routes through `LiteLLMClient` by default so providers, fallbacks,
structured outputs, token/USD tracking, and optional Langfuse callbacks share
one unified path. `OpenAIClient` and `GeminiClient` remain available for
explicit legacy use (`LLM_PROVIDER=openai|gemini`).

Each individual model call is guarded by a 60-second asyncio timeout.
"""
import asyncio
import json
import os
from abc import ABC, abstractmethod

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI

logger = structlog.get_logger(__name__)

_LLM_TIMEOUT = 60.0  # seconds per individual model call


def resolve_llm_provider(provider: str | None = None) -> str:
    """Return the effective LLM provider (default: litellm)."""
    if provider:
        return provider.lower()
    from jobpilot.core.config import get_settings

    return (get_settings().LLM_PROVIDER or "litellm").lower()


class BaseLLMClient(ABC):
    """Abstract base class for LLM interactions."""

    async def process_message(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict = None,
        temperature: float = 0.3,
        callbacks: list = None,
    ) -> "str | dict":
        raw_response = await self._execute_inference(
            system_prompt, user_prompt, temperature, is_json=bool(response_schema), callbacks=callbacks
        )

        if response_schema:
            return self._parse_json(raw_response)

        return raw_response

    @abstractmethod
    async def _execute_inference(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        is_json: bool = False,
        callbacks: list = None,
    ) -> str:
        pass

    def _parse_json(self, raw_response: str) -> "dict | list":
        try:
            return json.loads(raw_response)
        except Exception:
            pass

        try:
            cleaned = raw_response.strip()
            if cleaned.startswith("```json"):
                cleaned = cleaned[7:]
            elif cleaned.startswith("```"):
                cleaned = cleaned[3:]
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3]
            cleaned = cleaned.strip()

            start_obj = cleaned.find("{")
            start_arr = cleaned.find("[")

            start = -1
            end = 0
            if start_obj != -1 and (start_arr == -1 or start_obj < start_arr):
                start = start_obj
                end = cleaned.rfind("}") + 1
            elif start_arr != -1:
                start = start_arr
                end = cleaned.rfind("]") + 1

            if start != -1 and end != 0:
                return json.loads(cleaned[start:end])

            return json.loads(cleaned)
        except Exception:
            raise ValueError(f"Failed to parse JSON from response: {raw_response}")


_openai_rr_idx = 0
_gemini_rr_idx = 0


class OpenAIClient(BaseLLMClient):
    """OpenAI chat client with deterministic primary-first fallback."""

    def __init__(self, api_key: str, primary_model: str = "gpt-4o-mini") -> None:
        self.api_key = api_key
        candidates = [primary_model, "gpt-4o"]
        deduped: list[str] = []
        for model in candidates:
            if model and model not in deduped:
                deduped.append(model)
        self.models = deduped

    async def _execute_inference(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        is_json: bool = False,
        callbacks: list = None,
    ) -> str:
        # Always try primary model first; fall back deterministically only on error/timeout.
        models_to_try = self.models[:2]

        if is_json:
            system_prompt += (
                "\n\nCRITICAL: Respond ONLY with valid JSON. Do not use markdown blocks."
            )

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ]

        last_exception: Exception | None = None
        for model_name in models_to_try:
            try:
                llm = ChatOpenAI(
                    model=model_name,
                    temperature=temperature,
                    api_key=self.api_key,
                    streaming=bool(callbacks),
                )
                if is_json:
                    llm = llm.bind(response_format={"type": "json_object"})

                response = await asyncio.wait_for(
                    llm.ainvoke(messages, config={"callbacks": callbacks} if callbacks else None),
                    timeout=_LLM_TIMEOUT,
                )
                return response.content
            except asyncio.TimeoutError:
                logger.warning(
                    "openai_model_timeout", model=model_name, timeout=_LLM_TIMEOUT
                )
                last_exception = TimeoutError(
                    f"Model {model_name} timed out after {_LLM_TIMEOUT}s"
                )
            except Exception as e:
                logger.warning(
                    "openai_model_failed", model=model_name, error=str(e)
                )
                last_exception = e

        raise last_exception or Exception("All OpenAI model fallbacks failed.")


class GeminiClient(BaseLLMClient):
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.models = [
            "gemini-2.5-flash-lite",
            "gemini-2.5-flash",
        ]

    async def _execute_inference(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        is_json: bool = False,
        callbacks: list = None,
    ) -> str:
        # Deterministic primary-first order; fallback only on failure/timeout.
        models_to_try = self.models[:3]

        if is_json:
            system_prompt += (
                "\n\nCRITICAL: Respond ONLY with valid JSON. Do not use markdown blocks."
            )

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ]

        last_exception: Exception | None = None
        for model_name in models_to_try:
            try:
                llm_kwargs = {
                    "model": model_name,
                    "temperature": temperature,
                    "google_api_key": self.api_key,
                    "streaming": bool(callbacks),
                }
                if is_json:
                    llm_kwargs["response_mime_type"] = "application/json"
                llm = ChatGoogleGenerativeAI(**llm_kwargs)
                response = await asyncio.wait_for(
                    llm.ainvoke(messages, config={"callbacks": callbacks} if callbacks else None),
                    timeout=_LLM_TIMEOUT,
                )
                return response.content
            except asyncio.TimeoutError:
                logger.warning(
                    "gemini_model_timeout", model=model_name, timeout=_LLM_TIMEOUT
                )
                last_exception = TimeoutError(
                    f"Model {model_name} timed out after {_LLM_TIMEOUT}s"
                )
            except Exception as e:
                logger.warning(
                    "gemini_model_failed", model=model_name, error=str(e)
                )
                last_exception = e

        raise last_exception or Exception("All Gemini model fallbacks failed.")


def configure_litellm_observability(*, langfuse_enabled: bool = False) -> None:
    """Opt-in LiteLLM observability callback registration (Langfuse/OTel)."""
    if not langfuse_enabled:
        return
    try:
        import litellm

        for bucket_name in ("success_callback", "failure_callback"):
            current = list(getattr(litellm, bucket_name, None) or [])
            if "langfuse" not in current:
                current.append("langfuse")
                setattr(litellm, bucket_name, current)
        logger.info("litellm_langfuse_callbacks_enabled")
    except Exception as exc:
        logger.warning("litellm_observability_init_failed", error=str(exc))


class LiteLLMClient(BaseLLMClient):
    """Unified multi-provider client powered by LiteLLM SDK.

    Provides:
      - Deterministic primary-first model fallback across providers (OpenAI,
        Gemini, Anthropic, etc.)
      - Automatic token & USD cost accounting (`last_usage`, `total_usage`)
      - Direct telemetry publishing when callbacks expose `publisher`
      - Safe lazy import of `litellm` so unit tests & non-LiteLLM envs stay light
    """

    def __init__(
        self,
        models: list[str],
        api_key: str | None = None,
        provider_keys: dict[str, str] | None = None,
        timeout: float = _LLM_TIMEOUT,
    ) -> None:
        if not models:
            raise ValueError("LiteLLMClient requires at least one model name.")
        self.models = list(dict.fromkeys(models))
        self.api_key = api_key
        self.provider_keys = dict(provider_keys or {})
        self.timeout = timeout
        self.last_usage: dict = {}
        self.total_usage: dict = {
            "calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "cost_usd": 0.0,
        }

    def _record_usage(self, model_name: str, usage_obj: object, cost_usd: float) -> None:
        prompt_t = int(getattr(usage_obj, "prompt_tokens", 0) or 0)
        comp_t = int(getattr(usage_obj, "completion_tokens", 0) or 0)
        total_t = int(getattr(usage_obj, "total_tokens", 0) or (prompt_t + comp_t))
        self.last_usage = {
            "model": model_name,
            "prompt_tokens": prompt_t,
            "completion_tokens": comp_t,
            "total_tokens": total_t,
            "cost_usd": round(float(cost_usd or 0.0), 6),
        }
        self.total_usage["calls"] += 1
        self.total_usage["prompt_tokens"] += prompt_t
        self.total_usage["completion_tokens"] += comp_t
        self.total_usage["total_tokens"] += total_t
        self.total_usage["cost_usd"] = round(
            self.total_usage["cost_usd"] + float(cost_usd or 0.0), 6
        )

    async def _execute_inference(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        is_json: bool = False,
        callbacks: list = None,
    ) -> str:
        import litellm

        if is_json:
            system_prompt += (
                "\n\nCRITICAL: Respond ONLY with valid JSON. Do not use markdown blocks."
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        last_exception: Exception | None = None
        for model_name in self.models:
            try:
                call_kwargs = {
                    "model": model_name,
                    "messages": messages,
                    "temperature": temperature,
                    "timeout": self.timeout,
                }
                if self.api_key:
                    call_kwargs["api_key"] = self.api_key
                else:
                    # Resolve per-provider API key from Settings (pydantic-settings
                    # reads jobpilot/.env without always exporting to os.environ)
                    prefix = model_name.split("/", 1)[0].lower() if "/" in model_name else ""
                    key_for_prefix = self.provider_keys.get(prefix)
                    if key_for_prefix:
                        call_kwargs["api_key"] = key_for_prefix
                if is_json:
                    call_kwargs["response_format"] = {"type": "json_object"}

                resp = await asyncio.wait_for(
                    litellm.acompletion(**call_kwargs),
                    timeout=self.timeout,
                )
                content = resp.choices[0].message.content or ""
                usage_obj = getattr(resp, "usage", None)
                try:
                    cost = float(litellm.completion_cost(completion_response=resp) or 0.0)
                except Exception:
                    cost = 0.0
                self._record_usage(model_name, usage_obj, cost)

                # Forward token-level preview only if a callback explicitly streams tokens
                if callbacks:
                    for cb in callbacks:
                        if getattr(cb, "stream_tokens", False) and hasattr(cb, "on_llm_new_token"):
                            await cb.on_llm_new_token(content)
                        if hasattr(cb, "on_llm_end"):
                            await cb.on_llm_end(None)

                return content
            except asyncio.TimeoutError:
                logger.warning("litellm_model_timeout", model=model_name, timeout=self.timeout)
                last_exception = TimeoutError(f"Model {model_name} timed out after {self.timeout}s")
            except Exception as e:
                logger.warning("litellm_model_failed", model=model_name, error=str(e))
                last_exception = e

        raise last_exception or Exception("All LiteLLM model fallbacks failed.")


class LLMFactory:
    """Factory to instantiate the appropriate LLM client."""

    @staticmethod
    def get_client(provider: str | None = None, **kwargs) -> BaseLLMClient:
        from jobpilot.core.config import get_settings

        settings = get_settings()
        provider = resolve_llm_provider(provider)

        if provider == "litellm":
            configure_litellm_observability(langfuse_enabled=bool(settings.LANGFUSE_ENABLED))
            openai_key = settings.OPENAI_API_KEY or os.getenv("OPENAI_API_KEY") or ""
            gemini_key = settings.GEMINI_API_KEY or os.getenv("GEMINI_API_KEY") or ""
            provider_keys = {
                k: v
                for k, v in {"openai": openai_key, "gemini": gemini_key}.items()
                if v
            }

            models = kwargs.get("models")
            if not models and settings.LITELLM_MODELS:
                models = [m.strip() for m in settings.LITELLM_MODELS.split(",") if m.strip()]
            if not models:
                candidates: list[str] = []
                if kwargs.get("model"):
                    candidates.append(str(kwargs["model"]))
                if openai_key:
                    candidates.append(f"openai/{settings.OPENAI_MODEL or 'gpt-4.1-mini'}")
                if gemini_key:
                    candidates.append("gemini/gemini-2.5-flash-lite")
                if openai_key:
                    candidates.append("openai/gpt-4o")
                if not candidates:
                    candidates = [
                        f"openai/{settings.OPENAI_MODEL or 'gpt-4.1-mini'}",
                        "gemini/gemini-2.5-flash-lite",
                    ]
                models = list(dict.fromkeys(candidates))

            api_key = kwargs.get("api_key") or None
            return LiteLLMClient(models=models, api_key=api_key, provider_keys=provider_keys)

        if provider == "openai":
            api_key = (
                kwargs.get("api_key")
                or settings.OPENAI_API_KEY
                or os.getenv("OPENAI_API_KEY")
            )
            if not api_key:
                raise ValueError(
                    "OPENAI_API_KEY is not set. Add it to your .env file."
                )
            model = kwargs.get("model") or settings.OPENAI_MODEL or "gpt-4o-mini"
            return OpenAIClient(api_key=api_key, primary_model=model)

        if provider == "gemini":
            api_key = (
                kwargs.get("api_key")
                or settings.GEMINI_API_KEY
                or os.getenv("GEMINI_API_KEY")
            )
            if not api_key:
                raise ValueError(
                    "GEMINI_API_KEY is not set. Add it to your .env file."
                )
            return GeminiClient(api_key=api_key)

        raise ValueError(
            f"Unknown LLM provider: {provider}. Use 'litellm', 'openai', or 'gemini'."
        )


class ModelTierRouter:
    """Factory/router mapping logical v2 agent tiers to LiteLLM model lists.

    Tiers:
      - `fast`: Lead planner, evaluator, gap detector, JSON extraction
      - `researcher`: Parallel v2 sub-agents & snippet compression
      - `synthesis`: Cited Market Analysis Report & outreach drafting
    """

    _ENV_ATTR_BY_TIER = {
        "fast": "LITELLM_FAST_MODELS",
        "researcher": "LITELLM_RESEARCHER_MODELS",
        "synthesis": "LITELLM_SYNTHESIS_MODELS",
    }

    @classmethod
    def get_client(cls, tier: str = "fast", **kwargs) -> BaseLLMClient:
        from jobpilot.core.config import get_settings

        tier_key = (tier or "fast").strip().lower()
        if tier_key not in cls._ENV_ATTR_BY_TIER:
            raise ValueError(
                f"Unknown model tier: {tier!r}. Use: {sorted(cls._ENV_ATTR_BY_TIER)}"
            )

        settings = get_settings()
        raw_models = getattr(settings, cls._ENV_ATTR_BY_TIER[tier_key], "") or ""
        tier_models = [m.strip() for m in raw_models.split(",") if m.strip()]
        if tier_models:
            return LLMFactory.get_client(provider="litellm", models=tier_models, **kwargs)
        return LLMFactory.get_client(**kwargs)
