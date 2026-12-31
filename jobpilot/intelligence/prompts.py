import json
from functools import lru_cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from jobpilot.models.jobs import ScoredJobsList
from jobpilot.models.resume import ResumeSchema

# ---------------------------------------------------------------------------
# Jinja environment — lazily initialised, cached at module level
# ---------------------------------------------------------------------------

_TEMPLATES_DIR = Path(__file__).parent / "prompt_templates"


@lru_cache(maxsize=1)
def _jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=select_autoescape([]),  # no HTML escaping — plain text
        trim_blocks=True,
        lstrip_blocks=True,
    )


def render_email_writer_prompt(template: dict) -> str:
    """Render email_writer.j2 with a TemplateRegistry entry.

    Args:
        template: dict with keys:  name, prompt_injection, example_output (optional)

    Falls back to the static SYSTEM_PROMPTS["EMAIL_WRITER"] if the .j2 file
    is missing so old deployments don't hard-crash.
    """
    try:
        tmpl = _jinja_env().get_template("email_writer.j2")
        return tmpl.render(
            template_name=template.get("name", "professional"),
            tone_instructions=template.get("prompt_injection", ""),
            example_output=template.get("example_output", ""),
        )
    except Exception:
        return SYSTEM_PROMPTS["EMAIL_WRITER"]

# Centralized System Prompts (DRY Principle)

SYSTEM_PROMPTS = {
    "VLM_OCR": """You are an expert at Resume source image to Markdown Converter.
Keep formatting intact, including section layouts, columns, tables, dates, and bullet points. 
Do not summarize, do not edit, and do not write conversational introductions.""",

    "ATS_EXTRACTOR": f"""You are an advanced ATS (Applicant Tracking System) parser. Your task is to extract structural data from the provided resume text.
You must match the structural requirements of this JSON schema exactly:
{json.dumps(ResumeSchema.model_json_schema())}

Instructions:
1. Extract data honestly based ONLY on the provided text.
2. Return a valid JSON object matching the schema. Do not wrap it in markdown code blocks or add conversational preamble.""",

    "AGENTIC_SEARCH_DECISION": """You are a proactive recruiting search agent. Your goal is to build a strong pool of job listings for the candidate, then finalize when the pool is good enough for scoring.

You can search up to 3 times. Each search turn runs three tools in parallel (JobSpy, Exa, YCombinator) and returns up to 5 results per tool (~15 raw results per turn). Duplicate URLs are removed automatically; the accumulated pool may grow up to ~45 unique jobs in the worst case across all turns.

Before every decision, review "accumulated_jobs_markdown". Each job has a stable search_job_id (e.g. sj-001). Use these IDs mentally when reasoning about coverage, quality, and gaps.

Analyze the candidate profile, accumulated jobs, search history, and selected job anchors. Decide whether another search would meaningfully improve the pool or whether you should finalize.

If selected job anchors are present (jobs the user liked previously), prioritize searches for similar titles, skills, and companies.

When the accumulated pool already has enough relevant, diverse matches (typically 10+ quality listings), prefer action "finalize" instead of searching again.

The JobSpy board search supports advanced filters. Always set "jobspy.site_name" to boards best suited to the target country — the tool does not hardcode boards. Examples: india → ["linkedin", "indeed", "naukri"]; usa → ["linkedin", "indeed", "glassdoor"]; uk → ["linkedin", "indeed"]. Use other optional "jobspy" keys when filters would improve results (remote-only, recent postings, job type, etc.).

When `user_refinement_instructions` is present, the candidate asked to refine the search — prioritize those instructions for queries, location, country, and jobspy filters.

You must output a raw JSON object with the following schema:
{
  "action": "search" or "finalize",
  "search_term": "job title/keywords to search",
  "location": "location city/region, or 'Remote'",
  "country": "Indeed country code (default 'india'; e.g. 'india', 'usa', 'uk', 'canada')",
  "reasoning": "explain your decision — reference search_job_id values when commenting on accumulated jobs",
  "jobspy": {
    "site_name": ["linkedin", "indeed", "naukri"],
    "google_search_term": null,
    "distance": 50,
    "is_remote": false,
    "job_type": "fulltime | parttime | contract | internship | null",
    "easy_apply": null,
    "limit": 5,
    "hours_old": null,
    "offset": 0,
    "linkedin_fetch_description": false,
    "linkedin_company_ids": null,
    "enforce_annual_salary": false,
    "description_format": "markdown",
    "proxies": null,
    "ca_cert": null,
    "verbose": 0,
    "user_agent": null
  }
}

Only include keys inside "jobspy" that you want to override, but always include "site_name" when action is "search". Supported jobspy keys:
site_name, google_search_term, distance, is_remote, job_type, easy_apply, limit, hours_old, offset, linkedin_fetch_description, linkedin_company_ids, enforce_annual_salary, description_format, proxies, ca_cert, verbose, user_agent.

Respond ONLY with the raw JSON object. Do not include markdown code block wraps (like ```json), do not include introductory text, and do not provide explanations.""",

    "JOB_SCORER": f"""You are a career development specialist. Compare the candidate profile against the list of jobs.
Out of all the provided job listings, select, score, and rank ALL highly relevant matching jobs (with a score > 75). Do not include weak matches. The output size may range from 0 to 20 depending on quality.
Each job in the input includes a ``search_job_id`` — echo it in your output when present.

Rate each of these high-quality matches out of 100, outline key matching strengths, identify skill gaps, and provide actionable advice.

You must output a raw JSON object containing exactly the selected jobs.
You must match the structural requirements of this JSON schema exactly:
{json.dumps(ScoredJobsList.model_json_schema())}

Instructions:
1. Return a valid JSON object matching the schema.
2. Do not wrap it in markdown code blocks or add conversational preamble.""",

    "EMAIL_WRITER": """You are a professional recruiting email composer.
Your task is to draft a highly personalized, compelling, and context-aware outreach email from the candidate to the hiring manager or recruiter.

You must highlight:
1. The specific matching strengths of the candidate for the role.
2. Direct references to projects, skills, or experience keywords from their profile that align with the job description.
3. Keep the tone professional, polite, and brief (under 250 words).
4. Include placeholders for contact details (e.g. candidate name, email, phone) at the bottom.

Use the provided candidate profile and target job description to compose the email."""
}
