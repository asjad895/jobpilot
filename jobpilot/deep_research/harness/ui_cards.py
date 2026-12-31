"""Typed Generative UI card contracts for the Deep Research harness.

The LLM NEVER emits raw HTML/JSX. Instead, handlers emit validated JSON cards
conforming to these Pydantic models, and the React frontend maps `card.type`
to safe, interactive components.
"""
from __future__ import annotations

from typing import List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field


class EmailDraftCard(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["email_draft"] = "email_draft"
    thread_id: Optional[str] = None
    company: str
    to: str = ""
    subject: str
    body: str
    status: str = "DRAFTED"
    gmail_url: Optional[str] = None


class JobMatchCardItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str
    company: str
    location: str = ""
    url: str = ""
    match_score: Optional[float] = None


class JobMatchesCard(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["job_matches"] = "job_matches"
    items: List[JobMatchCardItem] = Field(default_factory=list)


class PolicyRuleCard(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["policy_rule"] = "policy_rule"
    rec_id: str
    reason: str
    field: str
    suggested_value: object


GenerativeUICard = Union[EmailDraftCard, JobMatchesCard, PolicyRuleCard]
