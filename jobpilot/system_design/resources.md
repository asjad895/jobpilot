Searched Anthropic "How we built our multi-agent research system" blog URL
Searched LangChain open_deep_research github URL

Here are the best industry and open-source references for building production **Deep Research** agents — grouped by what to learn from each for **JobPilot v2**:

---

### 1. Industry Engineering Breakdowns (Must-Read)
* **Anthropic — *How we built our multi-agent research system***
  https://www.anthropic.com/engineering/multi-agent-research-system
  * *Why read it:* The single best public blueprint for **Lead Orchestrator + parallel sub-agents**, isolated context windows, effort/budget scaling, tool-design rules, and evals.
* **Google — *Gemini Deep Research* (Interactions API / Agent)**
  https://ai.google.dev/gemini-api/docs/deep-research
  * *Why read it:* Shows how Google structures long-running background research tasks with planning, iterative web grounding, and cited synthesis.
* **OpenAI — *Introducing Deep Research***
  https://openai.com/index/introducing-deep-research/
  * *Why read it:* Good reference for browsing + multi-step reasoning, citation discipline, and handling uncertain/sparse evidence.
* **Perplexity — *Sonar Deep Research***
  https://docs.perplexity.ai/guides/deep-research
  * *Why read it:* Best reference for search-first synthesis, inline citation formatting, and balancing latency vs. research depth.

---

### 2. Top Open-Source Reference Repos
* **LangChain — `open_deep_research`**
  https://github.com/langchain-ai/open_deep_research
  * *Closest match to JobPilot:* Built on **LangGraph** with planner → HITL approval → parallel sub-researchers → final report synthesis, plus configurable models & search tools.
* **GPT-Researcher** *(you already have a copy in this workspace at `gpt-researcher/`)*
  https://github.com/assafelovic/gpt-researcher
  * *Why read it:* Planner/execution agent split, parallel scraping, source curation, and clean streaming progress updates.
* **Hugging Face — `smolagents` (Open Deep Research)**
  https://github.com/huggingface/smolagents
  * *Why read it:* Minimalist, readable example of code-driven dynamic tool calls and multi-step web research loops.
* **ByteDance — `deer-flow`**
  https://github.com/bytedance/deer-flow
  * *Why read it:* Production-style LangGraph multi-agent deep research harness with MCP support, human-in-the-loop plan editing, and podcast/report generation.

---

### 3. Suggested Reading Order for Your v2 Plan
1. Read **Anthropic's multi-agent post** (15 min) → validates your **Lead + Sub-Agent** & mini-budget design.
2. Skim **`langchain-ai/open_deep_research`** → mirrors your **LangGraph + Strategy/Factory** architecture closely.
3. Skim **`deer-flow`** → great reference for **MCP tool integration + UI plan editing**.