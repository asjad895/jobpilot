from pydantic import BaseModel, Field
from typing import List, Optional


class WorkExperience(BaseModel):
    company: str = Field(description="Name of the company or organization")
    role: str = Field(description="Job title / professional role")
    duration: str = Field(description="Dates or duration of employment (e.g., Jan 2022 - Present)")
    responsibilities: List[str] = Field(description="Key bullet points of tasks and achievements")


class Education(BaseModel):
    institution: str = Field(description="Name of the school, university, or boot camp")
    degree: str = Field(description="Degree, diploma, or certificate earned")
    year: str = Field(description="Year of graduation or completion")
    gpa: Optional[str] = Field(default=None, description="GPA or grade if mentioned")


class Project(BaseModel):
    name: str = Field(description="Project name or title")
    description: str = Field(description="What the project does and the candidate's role in it")
    tech_stack: List[str] = Field(default_factory=list, description="Technologies, frameworks, and tools used")
    url: Optional[str] = Field(default=None, description="Live link, GitHub repo, or demo URL if present")
    duration: Optional[str] = Field(default=None, description="Time period of the project if mentioned")


class Certification(BaseModel):
    name: str = Field(description="Certification or award name")
    issuer: Optional[str] = Field(default=None, description="Issuing organization or platform")
    year: Optional[str] = Field(default=None, description="Year obtained or expiry year")


class ResumeSchema(BaseModel):
    """Schema provided to the LLM to enforce JSON extraction format.

    Designed to satisfy both ATS systems and human recruiters.
    Every field maps to a visible section in the candidate profile UI.
    """
    # ── Identity ─────────────────────────────────────────────────────────────
    name: str = Field(description="Full name of the candidate")
    email: Optional[str] = Field(default=None, description="Primary email address")
    phone: Optional[str] = Field(default=None, description="Phone number with country code if present")
    location: Optional[str] = Field(
        default=None,
        description="City, state, or country the candidate is based in (e.g. 'San Francisco, CA' or 'Remote')"
    )

    # ── Social & Portfolio ────────────────────────────────────────────────────
    linkedin_url: Optional[str] = Field(default=None, description="Full LinkedIn profile URL")
    github_url: Optional[str] = Field(default=None, description="Full GitHub profile URL")
    portfolio_url: Optional[str] = Field(
        default=None,
        description="Personal website, portfolio, or any other professional link (Behance, Dribbble, etc.)"
    )

    # ── Narrative ─────────────────────────────────────────────────────────────
    summary: Optional[str] = Field(
        default=None,
        description=(
            "2-4 sentence professional summary. "
            "If no explicit summary section exists, synthesize one from the overall resume content."
        )
    )
    seniority_level: Optional[str] = Field(
        default=None,
        description=(
            "Inferred seniority level based on years of experience and role titles. "
            "One of: 'Intern', 'Junior', 'Mid-Level', 'Senior', 'Staff', 'Principal', 'Lead', 'Director', 'VP', 'C-Level'."
        )
    )
    total_years_experience: Optional[float] = Field(
        default=None,
        description="Total professional work experience in years (calculated from work history dates)"
    )
    target_roles: List[str] = Field(
        default_factory=list,
        description=(
            "Up to 4 job titles this candidate is best suited for, inferred from the resume. "
            "E.g. ['Senior Backend Engineer', 'Staff ML Engineer']."
        )
    )
    industries: List[str] = Field(
        default_factory=list,
        description="Industries the candidate has worked in (e.g. 'FinTech', 'SaaS', 'Healthcare')"
    )

    # ── Core Content ──────────────────────────────────────────────────────────
    skills: List[str] = Field(description="All technical and soft skills extracted verbatim from the resume")
    experience: List[WorkExperience] = Field(description="Chronological list of work experience, most recent first")
    education: List[Education] = Field(description="List of educational qualifications")
    projects: List[Project] = Field(
        default_factory=list,
        description="Standalone personal, open-source, or academic projects (distinct from work experience)"
    )
    certifications: List[Certification] = Field(
        default_factory=list,
        description="Professional certifications, licenses, or notable awards"
    )
    languages: List[str] = Field(
        default_factory=list,
        description="Human languages spoken (e.g. 'English (Native)', 'Arabic (Fluent)')"
    )
