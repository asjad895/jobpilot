"""Configurable Policy Engine (PDP / PEPs) & HITL Policy Recommendations.

Separates **Hard Policy** (deterministic Python enforcement — cannot be
weakened by LLM prompts or lower layers) from **Soft Preferences** (ranking &
planner steering).

Precedence (monotonic tightening — lower layers may tighten, NEVER loosen):
  1. Platform / Security Policy (immutable constants)
  2. Org / Tenant Policy
  3. User Hard Policy (DB settings)
  4. Campaign Override (per-run)
  5. Soft / Learned Preferences (swipe history — never enforces hard overrides)
"""
from __future__ import annotations

import fnmatch
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

from jobpilot.deep_research.guardrails import (
    PRIVILEGED_TOOL_PARAMS,
    sanitize_untrusted_text,
)
from jobpilot.deep_research.harness.governance.budget import RunBudgetPolicy
from jobpilot.deep_research.harness.evidence.ledger import _SALARY_RE, _parse_annual_dollars

PolicyAction = Literal["ALLOW", "MODIFY", "DENY", "WARN"]


class PolicyDecision(BaseModel):
    """Structured audit record emitted by every Policy Enforcement Point."""

    action: PolicyAction
    rule_id: str
    target: str
    reason: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ToolPolicy(BaseModel):
    """Tool/MCP access control, priority weights & forced parameter clamps."""

    allowed_tools: List[str] = Field(default_factory=lambda: ["*"])
    denied_tools: List[str] = Field(default_factory=list)
    priority_weights: Dict[str, float] = Field(default_factory=dict)
    force_params: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    blocked_domains: List[str] = Field(default_factory=list)


class JobFilterPolicy(BaseModel):
    """Hard deterministic filters + soft domain preferences."""

    # Hard filters (enforced deterministically post-tool)
    remote_only: bool = False
    excluded_companies: List[str] = Field(default_factory=list)
    min_salary_usd: Optional[int] = Field(default=None, ge=0)
    max_age_days: Optional[int] = Field(default=None, ge=1)

    # Soft preferences (planner/evaluator steering only)
    preferred_stages: List[str] = Field(default_factory=list)
    preferred_industries: List[str] = Field(default_factory=list)


class AgentPolicy(BaseModel):
    """Agent loop, HITL, citation, and communication settings."""

    research_strategy: Literal["static", "hybrid", "dynamic"] = "static"
    max_history_messages: int = Field(default=6, ge=2, le=40)
    max_depth: int = Field(default=2, ge=0, le=5)
    max_retries: int = Field(default=3, ge=0, le=5)
    hitl_plan_approval: Literal["always", "first_only", "off"] = "first_only"
    citation_mode: Literal["strict", "inline"] = "strict"
    tone_preference: str = "professional"


class EffectivePolicy(BaseModel):
    """Merged, monotonic policy object governing a single agent run."""

    security_blocked_params: List[str] = Field(
        default_factory=lambda: sorted(PRIVILEGED_TOOL_PARAMS)
    )
    budget: RunBudgetPolicy = Field(default_factory=RunBudgetPolicy)
    tools: ToolPolicy = Field(default_factory=ToolPolicy)
    filters: JobFilterPolicy = Field(default_factory=JobFilterPolicy)
    agent: AgentPolicy = Field(default_factory=AgentPolicy)


class PolicyRecommendation(BaseModel):
    """Suggested hard rule or tool preference promoted from observed user behavior."""

    rec_id: str
    category: Literal["filter", "tool", "agent"]
    field: str
    suggested_value: Any
    reason: str
    evidence_count: int


# ---------------------------------------------------------------------------
# Monotonic Policy Compiler (PDP)
# ---------------------------------------------------------------------------

def _matches_any_pattern(name: str, patterns: List[str]) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in patterns)


def _merge_allowed_lists(base: List[str], incoming: List[str]) -> List[str]:
    """Tighten allowed tool list: lower layer can only narrow, never widen."""
    if not incoming:
        return list(base)
    if base == ["*"]:
        return list(incoming)
    if incoming == ["*"]:
        return list(base)
    # Keep incoming items allowed by base, or base items matched by incoming
    result: List[str] = []
    for pat in incoming:
        if _matches_any_pattern(pat, base) and pat not in result:
            result.append(pat)
    for pat in base:
        if _matches_any_pattern(pat, incoming) and pat not in result:
            result.append(pat)
    return result


def _merge_layer(base: EffectivePolicy, layer: Dict[str, Any]) -> EffectivePolicy:
    """Apply a single policy override dict monotonically onto `base`."""
    if not layer or not isinstance(layer, dict):
        return base

    merged = base.model_copy(deep=True)

    # 1. Budget — strictly take minimum (tighter cap)
    if isinstance(layer.get("budget"), dict):
        b = layer["budget"]
        if b.get("max_cost_usd") is not None:
            merged.budget.max_cost_usd = min(merged.budget.max_cost_usd, float(b["max_cost_usd"]))
        if b.get("max_total_tokens") is not None:
            merged.budget.max_total_tokens = min(merged.budget.max_total_tokens, int(b["max_total_tokens"]))
        if b.get("max_tool_calls") is not None:
            merged.budget.max_tool_calls = min(merged.budget.max_tool_calls, int(b["max_tool_calls"]))
        if b.get("max_wall_time_sec") is not None:
            merged.budget.max_wall_time_sec = min(merged.budget.max_wall_time_sec, float(b["max_wall_time_sec"]))

    # 2. Tools — deny unions, allowed intersects, blocked_domains unions, force_params merges
    if isinstance(layer.get("tools"), dict):
        t = layer["tools"]
        if isinstance(t.get("allowed_tools"), list):
            merged.tools.allowed_tools = _merge_allowed_lists(
                merged.tools.allowed_tools, [str(x) for x in t["allowed_tools"] if x]
            )
        if isinstance(t.get("denied_tools"), list):
            merged.tools.denied_tools = sorted(
                set(merged.tools.denied_tools) | {str(x) for x in t["denied_tools"] if x}
            )
        if isinstance(t.get("blocked_domains"), list):
            merged.tools.blocked_domains = sorted(
                set(merged.tools.blocked_domains)
                | {str(x).strip().lower() for x in t["blocked_domains"] if x}
            )
        if isinstance(t.get("priority_weights"), dict):
            for k, v in t["priority_weights"].items():
                try:
                    merged.tools.priority_weights[str(k)] = max(0.1, min(float(v), 5.0))
                except (TypeError, ValueError):
                    continue
        if isinstance(t.get("force_params"), dict):
            for tool_name, overrides in t["force_params"].items():
                if not isinstance(overrides, dict):
                    continue
                safe_overrides = {
                    k: v
                    for k, v in overrides.items()
                    if k not in PRIVILEGED_TOOL_PARAMS
                }
                existing = dict(merged.tools.force_params.get(tool_name) or {})
                existing.update(safe_overrides)
                merged.tools.force_params[tool_name] = existing

    # 3. Job filters — hard rules tighten monotonically
    if isinstance(layer.get("filters"), dict):
        f = layer["filters"]
        if f.get("remote_only") is True:
            merged.filters.remote_only = True
        if isinstance(f.get("excluded_companies"), list):
            merged.filters.excluded_companies = sorted(
                set(merged.filters.excluded_companies)
                | {str(c).strip() for c in f["excluded_companies"] if str(c).strip()}
            )
        if f.get("min_salary_usd") is not None:
            val = max(0, int(f["min_salary_usd"]))
            merged.filters.min_salary_usd = (
                val if merged.filters.min_salary_usd is None else max(merged.filters.min_salary_usd, val)
            )
        if f.get("max_age_days") is not None:
            val = max(1, int(f["max_age_days"]))
            merged.filters.max_age_days = (
                val if merged.filters.max_age_days is None else min(merged.filters.max_age_days, val)
            )
        if isinstance(f.get("preferred_stages"), list):
            merged.filters.preferred_stages = [str(s) for s in f["preferred_stages"] if s]
        if isinstance(f.get("preferred_industries"), list):
            merged.filters.preferred_industries = [str(i) for i in f["preferred_industries"] if i]

    # 4. Agent behavior — depth/retries tighten; strict citation cannot downgrade to inline
    if isinstance(layer.get("agent"), dict):
        a = layer["agent"]
        if a.get("research_strategy") in {"static", "hybrid", "dynamic"}:
            merged.agent.research_strategy = a["research_strategy"]
        if a.get("max_depth") is not None:
            merged.agent.max_depth = min(merged.agent.max_depth, max(0, int(a["max_depth"])))
        if a.get("max_retries") is not None:
            merged.agent.max_retries = min(merged.agent.max_retries, max(0, int(a["max_retries"])))
        if a.get("hitl_plan_approval") in {"always", "first_only", "off"}:
            merged.agent.hitl_plan_approval = a["hitl_plan_approval"]
        if a.get("citation_mode") == "strict":
            merged.agent.citation_mode = "strict"
        elif a.get("citation_mode") == "inline" and merged.agent.citation_mode != "strict":
            merged.agent.citation_mode = "inline"
        if isinstance(a.get("tone_preference"), str) and a["tone_preference"].strip():
            merged.agent.tone_preference = a["tone_preference"].strip().lower()

    # Immutable platform security invariant
    merged.security_blocked_params = sorted(
        set(merged.security_blocked_params) | set(PRIVILEGED_TOOL_PARAMS)
    )
    return merged


def compile_effective_policy(
    *,
    platform_policy: Optional[Dict[str, Any]] = None,
    org_policy: Optional[Dict[str, Any]] = None,
    user_policy: Optional[Dict[str, Any]] = None,
    campaign_override: Optional[Dict[str, Any]] = None,
) -> EffectivePolicy:
    """Compile the single immutable `EffectivePolicy` across all precedence tiers."""
    effective = EffectivePolicy()
    for layer in (platform_policy, org_policy, user_policy, campaign_override):
        if layer:
            effective = _merge_layer(effective, layer)
    return effective


# ---------------------------------------------------------------------------
# Policy Enforcement Points (PEPs)
# ---------------------------------------------------------------------------

_ONSITE_RE = re.compile(r"\b(on[-\s]?site|in[-\s]?office)\b", re.IGNORECASE)
_REMOTE_RE = re.compile(r"\b(remote|work\s+from\s+home|wfh|distributed)\b", re.IGNORECASE)


def _extract_max_salary_usd(job: Dict[str, Any]) -> Optional[int]:
    sal_text = " ".join(
        [
            sanitize_untrusted_text(job.get("salary_range") or "", 100),
            sanitize_untrusted_text(job.get("description") or "", 500),
        ]
    )
    vals: List[int] = []
    for m in _SALARY_RE.finditer(sal_text):
        low = _parse_annual_dollars(m.group(1), m.group(2))
        if low is not None:
            vals.append(low)
        if m.group(3):
            high = _parse_annual_dollars(m.group(3), m.group(4))
            if high is not None:
                vals.append(high)
    return max(vals) if vals else None


class PolicyEngine:
    """Runtime enforcer executing PEP-2, PEP-3, and PEP-4 against EffectivePolicy."""

    def __init__(self, policy: Optional[EffectivePolicy] = None) -> None:
        self.policy = policy or EffectivePolicy()

    def check_and_transform_tool_call(
        self, tool_name: str, raw_params: Dict[str, Any]
    ) -> Tuple[bool, Dict[str, Any], List[PolicyDecision]]:
        """PEP-3: Authorize tool, strip privileged keys & apply forced clamps."""
        decisions: List[PolicyDecision] = []
        target = f"tool:{tool_name}"

        # 1. Explicit deny always wins
        if _matches_any_pattern(tool_name, self.policy.tools.denied_tools):
            decisions.append(
                PolicyDecision(
                    action="DENY",
                    rule_id="tools.denied_tools",
                    target=target,
                    reason=f"Tool '{tool_name}' is blocked by policy.",
                )
            )
            return False, {}, decisions

        # 2. Allowlist check
        if not _matches_any_pattern(tool_name, self.policy.tools.allowed_tools):
            decisions.append(
                PolicyDecision(
                    action="DENY",
                    rule_id="tools.allowed_tools",
                    target=target,
                    reason=f"Tool '{tool_name}' is not in the allowed tools policy.",
                )
            )
            return False, {}, decisions

        params = dict(raw_params or {})

        # 3. Strip immutable platform-privileged params
        blocked = sorted(set(self.policy.security_blocked_params).intersection(params.keys()))
        if blocked:
            for k in blocked:
                params.pop(k, None)
            decisions.append(
                PolicyDecision(
                    action="MODIFY",
                    rule_id="security.blocked_params",
                    target=target,
                    reason=f"Removed privileged parameters: {', '.join(blocked)}",
                )
            )

        # 4. Enforce forced per-tool params
        forced = self.policy.tools.force_params.get(tool_name) or {}
        if forced:
            for k, v in forced.items():
                if k not in self.policy.security_blocked_params:
                    params[k] = v
            decisions.append(
                PolicyDecision(
                    action="MODIFY",
                    rule_id="tools.force_params",
                    target=target,
                    reason=f"Applied forced parameters: {', '.join(sorted(forced.keys()))}",
                )
            )

        # 5. Automatic hard remote_only clamp for jobspy
        if self.policy.filters.remote_only and tool_name == "jobspy":
            if not params.get("is_remote"):
                params["is_remote"] = True
                decisions.append(
                    PolicyDecision(
                        action="MODIFY",
                        rule_id="filters.remote_only",
                        target=target,
                        reason="Clamped is_remote=True per remote_only hard policy.",
                    )
                )

        if not decisions:
            decisions.append(
                PolicyDecision(
                    action="ALLOW",
                    rule_id="tools.default_allow",
                    target=target,
                    reason="Tool call satisfies active policy.",
                )
            )
        return True, params, decisions

    def filter_results(
        self, jobs: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], List[PolicyDecision]]:
        """PEP-4: Deterministically drop results violating hard user/org filters."""
        kept: List[Dict[str, Any]] = []
        decisions: List[PolicyDecision] = []

        excluded_lower = {c.lower() for c in self.policy.filters.excluded_companies}
        blocked_domains = [d.lower() for d in self.policy.tools.blocked_domains]
        remote_only = self.policy.filters.remote_only
        min_salary = self.policy.filters.min_salary_usd

        for job in jobs or []:
            title = sanitize_untrusted_text(job.get("title") or "role", 80)
            company = sanitize_untrusted_text(job.get("company") or "", 100).strip()
            url = str(job.get("job_url") or job.get("url") or "").lower()
            loc = sanitize_untrusted_text(job.get("location") or "", 100)
            desc = sanitize_untrusted_text(job.get("description") or "", 400)

            # Domain blocklist
            if blocked_domains and any(d in url for d in blocked_domains):
                decisions.append(
                    PolicyDecision(
                        action="DENY",
                        rule_id="tools.blocked_domains",
                        target=title,
                        reason="URL matches blocked domain policy.",
                    )
                )
                continue

            # Excluded companies
            if excluded_lower and company.lower() in excluded_lower:
                decisions.append(
                    PolicyDecision(
                        action="DENY",
                        rule_id="filters.excluded_companies",
                        target=f"{title} @ {company}",
                        reason=f"Company '{company}' is excluded by hard policy.",
                    )
                )
                continue

            # Remote-only (drop only when clearly onsite and NOT remote)
            if remote_only:
                combined_loc = f"{loc} {desc[:200]}"
                if _ONSITE_RE.search(combined_loc) and not _REMOTE_RE.search(combined_loc):
                    decisions.append(
                        PolicyDecision(
                            action="DENY",
                            rule_id="filters.remote_only",
                            target=f"{title} @ {company or 'unknown'}",
                            reason="Dropped onsite-only listing per remote_only hard policy.",
                        )
                    )
                    continue

            # Minimum salary (drop only when listing explicitly reports a lower max salary)
            if min_salary is not None:
                max_sal = _extract_max_salary_usd(job)
                if max_sal is not None and max_sal < min_salary:
                    decisions.append(
                        PolicyDecision(
                            action="DENY",
                            rule_id="filters.min_salary_usd",
                            target=f"{title} @ {company or 'unknown'}",
                            reason=f"Max salary (${max_sal:,}) is below minimum (${min_salary:,}).",
                        )
                    )
                    continue

            kept.append(job)

        return kept, decisions

    def planner_guidance_text(self) -> str:
        """PEP-2: Render soft preferences & tool priority hints for planner prompts."""
        lines: List[str] = []
        if self.policy.tools.priority_weights:
            ordered = sorted(
                self.policy.tools.priority_weights.items(),
                key=lambda kv: kv[1],
                reverse=True,
            )
            lines.append(
                "Tool preference weights: "
                + ", ".join(f"{name}={weight}" for name, weight in ordered)
            )
        if self.policy.filters.preferred_industries:
            lines.append("Preferred industries: " + ", ".join(self.policy.filters.preferred_industries))
        if self.policy.filters.preferred_stages:
            lines.append("Preferred company stages: " + ", ".join(self.policy.filters.preferred_stages))
        if self.policy.filters.remote_only:
            lines.append("Hard requirement: Remote roles only.")
        return "\n".join(lines) if lines else "(none)"


# ---------------------------------------------------------------------------
# HITL Policy Recommendation Engine (Preferences -> Suggested Hard Rules)
# ---------------------------------------------------------------------------

def recommend_policy_updates(
    feedback_events: List[Dict[str, Any]],
    current_policy: EffectivePolicy,
    *,
    min_signal_count: int = 3,
) -> List[PolicyRecommendation]:
    """Promote repeated user swipe/feedback patterns into explicit policy suggestions.

    Expected event shape:
        {"action": "reject" | "approve", "company": "...", "location": "...", "source": "..."}
    Never mutates policy automatically — callers present suggestions for user approval.
    """
    recommendations: List[PolicyRecommendation] = []
    if not feedback_events:
        return recommendations

    rejected_onsite = 0
    rejected_companies: Counter[str] = Counter()
    approved_sources: Counter[str] = Counter()
    excluded_lower = {c.lower() for c in current_policy.filters.excluded_companies}

    for ev in feedback_events:
        action = str(ev.get("action") or "").lower()
        company = str(ev.get("company") or "").strip()
        loc = str(ev.get("location") or "")
        source = str(ev.get("source") or "").strip().lower()

        if action == "reject":
            if _ONSITE_RE.search(loc) and not _REMOTE_RE.search(loc):
                rejected_onsite += 1
            if company and company.lower() not in {"unknown", "see url"}:
                rejected_companies[company] += 1
        elif action == "approve" and source:
            approved_sources[source] += 1

    # 1. Suggest remote_only hard rule
    if not current_policy.filters.remote_only and rejected_onsite >= min_signal_count:
        recommendations.append(
            PolicyRecommendation(
                rec_id="rec:remote_only",
                category="filter",
                field="filters.remote_only",
                suggested_value=True,
                reason=f"You rejected {rejected_onsite} onsite-only roles. Enable Remote Only as a hard filter?",
                evidence_count=rejected_onsite,
            )
        )

    # 2. Suggest excluding repeatedly rejected companies
    for comp, count in rejected_companies.most_common(3):
        if count >= min_signal_count and comp.lower() not in excluded_lower:
            recommendations.append(
                PolicyRecommendation(
                    rec_id=f"rec:exclude_company:{comp.lower()}",
                    category="filter",
                    field="filters.excluded_companies",
                    suggested_value=comp,
                    reason=f"You rejected {count} roles at {comp}. Add {comp} to excluded companies?",
                    evidence_count=count,
                )
            )

    # 3. Suggest boosting heavily approved source priority
    for src, count in approved_sources.most_common(2):
        current_weight = current_policy.tools.priority_weights.get(src, 1.0)
        if count >= min_signal_count and current_weight < 1.3:
            recommendations.append(
                PolicyRecommendation(
                    rec_id=f"rec:boost_tool:{src}",
                    category="tool",
                    field=f"tools.priority_weights.{src}",
                    suggested_value=1.5,
                    reason=f"You approved {count} roles from {src}. Increase its search priority?",
                    evidence_count=count,
                )
            )

    return recommendations
