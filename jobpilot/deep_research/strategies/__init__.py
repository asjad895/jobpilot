"""Deep Research v2 Strategy & Factory package."""
from jobpilot.deep_research.strategies.base import (
    ResearchStrategy,
    SubAgentRole,
    SubAgentResult,
    SubAgentTask,
)
from jobpilot.deep_research.strategies.dynamic import DynamicSubAgentStrategy
from jobpilot.deep_research.strategies.factory import ResearchStrategyFactory
from jobpilot.deep_research.strategies.hybrid import HybridStrategy, detect_evidence_gaps
from jobpilot.deep_research.strategies.static import StaticGraphStrategy
from jobpilot.deep_research.strategies.sub_agent import SubAgentRunner

__all__ = [
    "DynamicSubAgentStrategy",
    "HybridStrategy",
    "ResearchStrategy",
    "ResearchStrategyFactory",
    "StaticGraphStrategy",
    "SubAgentResult",
    "SubAgentRole",
    "SubAgentRunner",
    "SubAgentTask",
    "detect_evidence_gaps",
]
