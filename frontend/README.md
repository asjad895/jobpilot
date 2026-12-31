# JobPilot Frontend

React 19 + TypeScript + Vite + Tailwind CSS frontend for **JobPilot**.

## Features
- **Agent Radar** (`src/pages/AgentRadar.tsx`) — Live WebSocket telemetry stream with Redis Streams replay and cooperative run cancellation.
- **Sourced Jobs** (`src/pages/SourcedJobs.tsx`) — Tinder-style job review and approval workflow.
- **Outreach Hub** (`src/pages/OutreachHub.tsx`) — AI-drafted outreach emails with human-in-the-loop editing and feedback.
- **Reports** (`src/components/ReportMarkdown.tsx`) — Cited GFM market analysis reports.

## Local Development

```bash
cp .env.example .env.local
npm install
npm run dev
```

Vite proxies `/api` and `/ws` requests to `http://localhost:8000` (see `vite.config.ts`).

## Checks

```bash
npm run lint
npm run build
```
