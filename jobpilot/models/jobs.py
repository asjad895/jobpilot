from pydantic import BaseModel, Field
from typing import List

class ScoredJob(BaseModel):
    job_url: str = Field(..., description="The original URL of the job listing.")
    search_job_id: str | None = Field(
        default=None,
        description="The search_job_id from the accumulated pool (e.g. sj-001), when present.",
    )
    match_score: int = Field(..., description="The AI-determined match score out of 100.")
    why_its_a_match: str = Field(..., description="A short, compelling explanation of why the candidate is a great fit for this specific role, referencing their projects or skills.")
    skill_gaps: str = Field(..., description="Brief mention of any missing skills or areas where the candidate falls short.")

class ScoredJobsList(BaseModel):
    top_jobs: List[ScoredJob] = Field(..., description="The highly relevant matching jobs from the provided list, ranked from highest match score to lowest. Only include jobs with a strong match (score > 75).")
