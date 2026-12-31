# Security Policy

## Supported Versions

Only the latest state of the `main` branch is actively supported.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report vulnerabilities privately via GitHub's **Security Advisories** ("Report a vulnerability" on the repository's Security tab). Include:
- A clear description of the issue and potential impact
- Steps to reproduce or a minimal proof of concept
- Any suggested remediation, if known

## Security Architecture Notes

- **Authentication:** Production deployments should set `AUTH_REQUIRED=true` and a strong random `JWT_SECRET` in `jobpilot/.env`.
- **Secrets:** Never commit `jobpilot/.env`, `frontend/.env.local`, or local `.db` files.
- **Untrusted Inputs:** External job listings, URLs, and user feedback are isolated inside `<untrusted_*>` delimiters and screened in `jobpilot/deep_research/guardrails.py`.
- **Uploads:** Resume uploads enforce UUID validation, `.pdf` extension checks, and PDF magic-byte validation (`validate_pdf_bytes`).
