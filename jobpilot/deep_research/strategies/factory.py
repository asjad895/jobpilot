"""Factory for selecting and registering Deep Research execution strategies."""
from __future__ import annotations

from typing import Dict, List, Optional, Type

from jobpilot.deep_research.harness.governance.policy import EffectivePolicy
from jobpilot.deep_research.strategies.base import ResearchStrategy
from jobpilot.deep_research.strategies.dynamic import DynamicSubAgentStrategy
from jobpilot.deep_research.strategies.hybrid import HybridStrategy
from jobpilot.deep_research.strategies.static import StaticGraphStrategy


class ResearchStrategyFactory:
    """Creates the configured `ResearchStrategy` (`static | hybrid | dynamic`)."""

    _registry: Dict[str, Type[ResearchStrategy]] = {
        "static": StaticGraphStrategy,
        "hybrid": HybridStrategy,
        "dynamic": DynamicSubAgentStrategy,
    }

    @classmethod
    def register(cls, name: str, strategy_cls: Type[ResearchStrategy]) -> None:
        key = (name or "").strip().lower()
        if not key:
            raise ValueError("Strategy name must be non-empty.")
        cls._registry[key] = strategy_cls

    @classmethod
    def available(cls) -> List[str]:
        return sorted(cls._registry.keys())

    @classmethod
    def create(
        cls,
        mode: Optional[str] = None,
        *,
        policy: Optional[EffectivePolicy] = None,
    ) -> ResearchStrategy:
        from jobpilot.core.config import get_settings

        policy_mode = getattr(getattr(policy, "agent", None), "research_strategy", None)
        selected = (
            mode
            or policy_mode
            or getattr(get_settings(), "DEEP_RESEARCH_STRATEGY", None)
            or "static"
        ).strip().lower()

        strategy_cls = cls._registry.get(selected)
        if strategy_cls is None:
            raise ValueError(
                f"Unknown research strategy: {selected!r}. Available: {cls.available()}"
            )
        return strategy_cls()
