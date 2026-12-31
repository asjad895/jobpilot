from typing import Dict, Any, List

class TemplateRegistry:
    """Registry for email templates.
    
    Provides a central lookup for email drafting styles, allowing
    dynamic registration of new styles at runtime.
    """
    
    def __init__(self) -> None:
        self._templates: Dict[str, Dict[str, str]] = {}

    def register(self, template_id: str, name: str, description: str, prompt_injection: str, example_output: str) -> None:
        """Register a template under the given template_id."""
        self._templates[template_id] = {
            "id": template_id,
            "name": name,
            "description": description,
            "prompt_injection": prompt_injection,
            "example_output": example_output
        }

    def get(self, template_id: str) -> Dict[str, str]:
        """Look up a registered template by ID. Returns the professional template as fallback."""
        return self._templates.get(template_id, self._templates.get("professional", {}))

    def list_templates(self) -> List[Dict[str, str]]:
        """Return all registered templates as a list."""
        return list(self._templates.values())

# Module-level singleton
email_template_registry = TemplateRegistry()

# Register default templates
email_template_registry.register(
    template_id="professional",
    name="Highly Professional & Concise",
    description="Strictly business. Direct, polite, and focuses purely on matching qualifications without fluff.",
    prompt_injection="""Your tone must be highly professional, polite, and concise (under 200 words).
Focus strictly on how the candidate's skills directly solve the company's needs. Use formal language.
Do not use enthusiastic exclamation marks or casual greetings.""",
    example_output="Dear Hiring Team,\n\nI am writing to express my interest in the Software Engineer role. My background in building scalable systems using Python and React aligns perfectly with the requirements outlined in the job description.\n\nIn my previous role, I reduced latency by 30% and I am confident I can bring similar technical rigor to your team.\n\nI look forward to discussing how my qualifications meet your needs.\n\nBest regards,\n[Candidate Name]"
)

email_template_registry.register(
    template_id="enthusiastic",
    name="Enthusiastic & Passionate",
    description="High energy. Shows genuine excitement for the company's mission and product.",
    prompt_injection="""Your tone must be enthusiastic, passionate, and energetic.
Show genuine excitement about the company's mission. Use an optimistic and forward-looking voice.
It is acceptable to use a few exclamation marks to convey excitement, but remain professional.""",
    example_output="Hi Hiring Team!\n\nI was incredibly excited to see the Software Engineer opening at your company! I have been following your recent product launches, and the opportunity to contribute to such an innovative team is exactly what I am looking for.\n\nMy deep experience with Python and React makes me a perfect fit to hit the ground running. I would absolutely love to bring my passion and technical skills to your engineering organization.\n\nLet's chat soon!\n\nWarmly,\n[Candidate Name]"
)

email_template_registry.register(
    template_id="direct",
    name="Direct & Results-Oriented",
    description="Startup style. Cuts to the chase, highlights metrics, and emphasizes impact.",
    prompt_injection="""Your tone must be direct, punchy, and results-oriented.
Do not use fluff or overly formal pleasantries. Focus heavily on metrics, impact, and exactly what value the candidate will bring on day one.
Use short sentences or bullet points if necessary.""",
    example_output="Hi Team,\n\nI saw the Software Engineer opening and wanted to reach out directly. \n\nI specialize in shipping robust Python/React applications. Most recently, I architected a microservice that scaled to 1M+ MAU and decreased infrastructure costs by 20%.\n\nI thrive in fast-paced environments and I'm ready to drive similar results for you.\n\nLet's connect this week.\n\nBest,\n[Candidate Name]"
)

email_template_registry.register(
    template_id="casual",
    name="Casual Startup Vibe",
    description="Friendly and conversational. Treats the recruiter like a peer.",
    prompt_injection="""Your tone must be casual, conversational, and friendly, like reaching out to a peer on LinkedIn.
Avoid formal corporate jargon. Use natural, conversational phrasing.
Keep it very brief (under 150 words).""",
    example_output="Hey there,\n\nI came across the Software Engineer role and it looks right up my alley. \n\nI've spent the last few years deep in the Python and React ecosystem, building out some pretty complex user interfaces. I really like the direction your team is taking with the new platform, and I think my background is a great match for what you're trying to build.\n\nWould love to chat and see if there's a fit here.\n\nCheers,\n[Candidate Name]"
)
