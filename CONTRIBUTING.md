# Contributing to JobPilot

Thank you for your interest in contributing to JobPilot!

## Getting Started

1. Fork the repository and create a feature branch from `main`.
2. Copy `jobpilot/.env.example` to `jobpilot/.env` and `frontend/.env.example` to `frontend/.env.local`.
3. Install backend dependencies (`pip install -r jobpilot/requirements.txt`) and frontend dependencies (`cd frontend && npm ci`).

## Development Guidelines

- **Harness & Guardrails:** Keep deterministic security, policy enforcement, budget caps, and citation verification in `jobpilot/deep_research/harness/` and `jobpilot/deep_research/guardrails.py`. Never bypass `<untrusted_*>` boundaries or `ToolRegistry` schema checks.
- **Secrets:** Never commit `.env`, API keys, database URLs, or uploaded resume PDFs.
- **Tests & Checks:** Run backend unit tests (`pytest -m unit jobpilot/tests -q`) and frontend checks (`cd frontend && npm run lint && npm run build`) before opening a pull request.

## Submitting a Pull Request

1. Keep PRs focused and well-scoped.
2. Fill out the pull request template completely, including verification steps.
3. Update relevant docs in `jobpilot/system_design/` or `README.md` if architecture or environment variables change.
