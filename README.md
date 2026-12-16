<div align="center">

<img src="web/public/brand-icon.svg" alt="Y-Point Logo" width="76" height="76" />

# Y-Point

**A lightweight, self-hosted multi-agent team platform — skip manual setup, recruit a full Agent Team in one chat turn, and deliver with built-in SOP & quality review.**

[English](README.md) · [简体中文](README.zh-CN.md)

[![CI](https://github.com/ExileLine/y-point/actions/workflows/ci.yml/badge.svg)](https://github.com/ExileLine/y-point/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Async-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React 18](https://img.shields.io/badge/React-18%20%2B%20TypeScript-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![PydanticAI](https://img.shields.io/badge/Runtime-PydanticAI-E92063)](https://ai.pydantic.dev/)
[![AG-UI](https://img.shields.io/badge/Protocol-AG--UI%20SSE-111827)](https://github.com/ag-ui-protocol/ag-ui)
[![OpenSandbox](https://img.shields.io/badge/Sandbox-OpenSandbox-2563EB)](https://github.com/opensandbox-group/OpenSandbox)
[![pgvector](https://img.shields.io/badge/Vector-pgvector-336791?logo=postgresql&logoColor=white)](https://github.com/pgvector/pgvector)

[Screenshots](#screenshots) · [Quick Start](#quick-start) · [Key Features](#key-features) · [Architecture](#architecture) · [Deployment Guide](docs/DEPLOYMENT.md) · [Issues](https://github.com/ExileLine/y-point/issues)

<br />

<img src="docs/images/chat-workspace.png" alt="Y-Point Multi-Agent Collaborative Workspace" width="100%" />

</div>

---

## Why Y-Point?

Most self-hosted AI agent platforms force an awkward trade-off: either a thin chat wrapper with no real tool execution/observability, or a sprawling 10-container stack (ClickHouse + MinIO + Kafka + separate tracing suites) just to run a few agents.

**Y-Point** is built for teams and engineers who want **production-grade multi-agent orchestration in a clean, lightweight footprint**:

- **Zero-bloat deployment**: Start locally in 60 seconds with SQLite; scale to production with PostgreSQL (`pgvector`) + Redis + optional **OpenSandbox** in a single `docker-compose.yml`.
- **Transparent by default**: Every turn follows **Layer 1 Candidate Routing → Layer 2 Autonomous LLM Decision → Real-time Run Inspector**, with human-in-the-loop approval for risky tool calls.
- **Real document & artifact workflow**: Ingest 50 MB / 500K-char multi-format files (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.csv`, `.html`), run Vision LLM OCR on scanned PDFs, import **Anthropic-standard Skill bundles**, and preview generated `.docx`/`.pdf`/`.pptx`/`.html`/`.xlsx` deliverables directly in the browser.
- **Governed code execution**: Run custom Python/Bash tools and Skill scripts in ephemeral **OpenSandbox** containers with concurrency backpressure, image allowlists, per-user quotas, and persistent audit trails.
- **Built-in observability, optional OTLP**: Inspect KPIs, P95 latency, TTFT, token spend, tool health, and user dislikes out of the box — or flip `OTEL_ENABLED=True` to export full traces to **Langfuse**, **Arize Phoenix**, or any OTLP backend.

### Positioning at a Glance

| Dimension | Y-Point | Thin Chat Wrappers *(e.g. OpenWebUI-style)* | Heavy Workflow Suites *(e.g. Dify-style)* |
| :--- | :--- | :--- | :--- |
| **Deployment footprint** | SQLite (60s local) or single Compose (`PostgreSQL + pgvector` + `Redis` + optional `OpenSandbox`) | Lightweight single or few containers | Multi-container stack (often 8–12+ services incl. separate vector/object/worker/tracing infra) |
| **Orchestration & streaming** | Native **PydanticAI** **Agent Team** (conversational recruiting + `coordinator` / `pipeline` SOP / `parallel_review` quality gate) + **AG-UI SSE** + Redis reconnect + HITL approvals + **Ask User** + **Mid-Run Steering** | Chat-first UI with plugins/functions | Visual drag-and-drop DAG / low-code workflow builder |
| **Code & script sandbox** | Governed **OpenSandbox** ephemeral containers (image allowlist, concurrency backpressure, per-user quotas, `/sandbox` audit) | Basic code interpreter or host-bound execution | Separate sandbox / code-runner service |
| **Long docs & Vision OCR** | 50 MB / 500K-char multi-format parsing, section-indexed reading tools, Vision LLM OCR & `pgvector` hybrid retrieval | Basic file upload & chunked RAG | Built-in KB pipeline (often separate vector DB) |
| **Skills & deliverable preview** | **Anthropic-standard Skill ZIP** import + non-blocking split-pane Canvas preview (`.docx`/`.pdf`/`.pptx`/`.xlsx`/`.html`/`.md`) | Markdown chat & lightweight web artifacts | Plugin marketplace & workflow text/JSON outputs |
| **Observability & eval** | Built-in zero-extra-container KPI / P95 / TTFT / token / dislike-replay dashboard + one-flag `OTEL_ENABLED=True` (Langfuse/Phoenix/OTLP) | Minimal built-in analytics | Basic logs out of the box; deeper tracing via external Langfuse/OTLP or paid tiers |

> *Choose a chat wrapper for personal multi-model chatting, a visual workflow suite for non-coder DAG assembly, or **Y-Point** when you want code-first multi-agent orchestration, governed script execution, and built-in analytics in a lean self-hosted footprint.*

---

## Screenshots

### Agent Team Console — 3 Collaboration Modes, Specialist/Reviewer Roles & Starter Templates (`/teams`)
*Group specialized agents into dedicated AI teams with explicit `specialist` / `reviewer` role divisions, team-shared knowledge bases & skills, 3 built-in starter templates, and 3 lightweight collaboration protocols: `coordinator` (free delegation), `pipeline` (ordered SOP handoff with optional human-confirmation breakpoints), and `parallel_review` (parallel production + Reviewer quality gate with rework rounds).*

![Agent Team Console](docs/images/teams-console.png)

### Conversational Team Recruiting ("对话一键招兵买马") & Inline Quick-Action Card (`/chat`)
*Describe roles, collaboration protocol, review rounds, and shared knowledge bases in natural language — the root agent invokes `create_agent_team` to recruit brand-new specialists & reviewers, bind the team to the current chat, display a docked team bar at the top, and render an inline quick-action card right below the reply.*

![Conversational Team Recruiting](docs/images/chat-team-recruit.png)

### Team SOP Handoff, Parallel Quality Review ("门下省") & Run Inspector Audit (`/chat`)
*Track active team members and ordered SOP stages directly in the fixed top team bar while specialists hand off deliverables through Reviewer quality checks (`VERDICT: PASS` / `REJECT` rework loop) — with full multi-agent tree, active team protocol, and routing audit inside the Run Inspector.*

![Team SOP Collaboration and Run Inspector](docs/images/chat-team-sop-collaboration.png)

### Composer `@Agent` Mention — Multi-Specialist Collaboration (`/chat`)
*Type `@` in the chat composer to pin one or more specialist sub-agents with inline capability profiles (tags, tools, skills, knowledge bases) — backed by Strategy B fit evaluation, automatic fallback, and Run Inspector audit.*

![Composer @Agent Mention](docs/images/chat-mention-at.png)

### Composer `/` Slash Prompt Templates (`/chat`)
*Type `/` at the start of input to insert personal or team-shared prompt templates (`/sla-review`, `/review`, `/prd`, `/summary`, `/sql`, `/translate`) with `{{placeholder}}` auto-selection and optional preset `@Agent` / thinking-mode linkage.*

![Composer / Slash Prompt Templates](docs/images/chat-slash-prompts.png)

### Structured Clarification — Ask User Multi-Question Form (`/chat`)
*Pause cleanly into an interactive Aether card supporting batched multi-question forms (single-select, multi-select, free text, custom notes, and skip-to-default) powered by PydanticAI native `CallDeferred(kind="question")`.*

![Ask User Multi-Question Form](docs/images/chat-ask-user-form.png)

### Conversational Scheduled Tasks & Inline Quick-Action Card (`/chat`)
*Create, query, modify, pause/resume, or trigger automated agent tasks directly via natural language in chat — complete with an inline action card for one-click dry-run, pause, and console jump-back.*

![Conversational Scheduled Tasks in Chat](docs/images/chat-semantic-automation.png)

### Scheduled Automations & Group Bot Webhooks Console (`/automations`)
*Manage APScheduler `Cron` / `Interval` / `Date` jobs with real-time scheduler status, single-flight protection, fresh or fixed session modes, and Feishu / WeCom / DingTalk / Slack / Custom webhook delivery.*

![Scheduled Automations Console](docs/images/automations-console.png)

### Run Inspector — Multi-Agent Delegation, Layer 1 Routing & Tool Audit (`/chat`)
*Inspect every turn end-to-end inside the chat workspace: 3-level coordinator/subagent execution tree, `@Agent` & Layer 1 routing decisions (Subagent, MCP, Knowledge Base, Skill, Custom Tool), per-agent task breakdown, tool call audit with latency previews, and linked deliverables.*

![Run Inspector Multi-Agent Routing & Audit](docs/images/run-inspector.png)

### Execution Trace Tree (`/runs`)
*Drill down into any historical multi-agent run to inspect nested agent depth (`depth 0 → 1 → 2`), `@Agent` & Layer 1 routing hit/skip decisions, grouped plan tasks, tool invocation timings, and one-click artifact previews.*

![Execution Trace Tree](docs/images/execution-trace-tree.png)

### Built-in Analytics & Eval Dashboard
*Zero-extra-container KPIs, token usage, P95/TTFT latency, model & agent breakdown, tool health, and one-click dislike replay.*

![Built-in Analytics & Eval Dashboard](docs/images/runs-analytics.png)

### OpenSandbox Governance, Pre-Built Python Image & Audit Console (`/sandbox`)
*Real-time concurrency slots, container image allowlists, curated pre-built business Python image presets (`yp-sandbox-py:3.12` with `pandas`/`openpyxl`/`python-docx`/`pypdf`/`matplotlib`), one-click warm-up, and persistent execution/rejection audit trails.*

![OpenSandbox Governance & Audit Console](docs/images/sandbox-governance.png)

### Anthropic-Standard Skills Center (`/skills`)
*Import standard Skill ZIP bundles (`SKILL.md`, `references/`, `assets/`, `scripts/`) with per-skill approval policies, auto-matching, and team sharing.*

![Anthropic-Standard Skills Center](docs/images/skills-center.png)

### Knowledge Bases & Hybrid Retrieval (`/knowledge-bases`)
*Manage multi-format document bases with `pgvector` hybrid retrieval, Vision OCR for scanned PDFs, per-KB Embedding bindings, team sharing, and online recall testing.*

![Knowledge Bases & Hybrid Retrieval](docs/images/knowledge-bases.png)

### Team User Management & Multi-User Isolation (`/users`)
*Admin-only team member console with single/multi-session login policies, instant session & API-key revocation on disable or password reset, and per-account private/shared resource isolation.*

![Team User Management](docs/images/users-management.png)

### Y-Point Aether Sign-In Experience (`/login`)
*Clean dual-column self-hosted workspace entry featuring a live-themed multi-agent runtime stage preview and instant light/dark toggle.*

![Y-Point Aether Sign-In](docs/images/login-page.png)

---

## Key Features

### 1. Multi-Agent Orchestration, Agent Teams & Run Inspector
- **Agent Teams ("对话一键招兵买马" + Lightweight SOP + Quality Review Gate, `/teams` + `/chat`)**: Assemble dedicated multi-agent teams with explicit `specialist` vs `reviewer` role division, 3 built-in starter templates (*Data Analysis & Reporting*, *Long-Doc Research & Proposal Review*, *24/7 Intel & Brief*), and 3 collaboration protocols — **`coordinator`** (dynamic free delegation), **`pipeline`** (ordered SOP handoff with optional human-confirmation checkpoints via `ask_user`), and **`parallel_review`** (parallel specialist drafting + Reviewer quality gate with `PASS / REJECT` rework rounds). Create, inspect, update, activate, or delete teams directly via natural language in chat (with inline `TeamActionCards` quick cards, fixed top team bar, and Run Inspector team audit); teams share knowledge bases, Skills, and working charter while keeping every member's execution context strictly isolated.
- **Coordinator + Specialist delegation**: Configure domain agents with tailored prompts, models, tools, skills, and knowledge bases; delegate dynamically or address specialists directly.
- **AG-UI SSE streaming**: Real-time streaming of reasoning, delegation trees, tool arguments/outputs, and session reconnect recovery backed by Redis Streams/PubSub.
- **Human-in-the-loop approvals**: Mark sensitive tools as requiring confirmation; runs pause cleanly at safe checkpoints and resume upon approval or rejection.
- **Mid-run context steering**: Append follow-up instructions, images, or documents while an agent is thinking, calling tools, or paused for approval — natively injected via PydanticAI `enqueue`/`dequeue` without discarding completed tool progress, with secondary reasoning dividers, pre-injection withdrawal, and Redis cross-worker broadcast.
- **Structured clarification (`ask_user`, single & multi-question forms)**: When requirements are ambiguous or key trade-offs need sign-off, the root agent invokes `ask_user` (powered by PydanticAI native `CallDeferred(kind="question")`) to pause cleanly into an interactive Aether card supporting single questions or batched multi-question forms (2–6 grouped items with single-select, multi-select, custom notes, free-text answers, or skip-to-default) — resuming seamlessly with preserved segmented reasoning and mid-run steering support.
- **Edit & resend, non-destructive Fork & Markdown export**: Edit any prior user turn to re-run cleanly in a new branch without overwriting original history, fork from any user or assistant checkpoint (with inherited document attachment access and provenance jump-back), and export or copy full conversations as structured Markdown with optional reasoning & tool audit sections.
- **Composer `@Agent` mention & `/` slash prompt templates**: Type `@` in the chat composer to pin one or more specialist sub-agents with inline capability profiles (tools, skills, knowledge bases) for the current turn — backed by Strategy B fit evaluation, automatic fallback with transparent explanations, sub-agent honest refusal, and Run Inspector visibility; type `/` at the start of input to insert personal or team-shared prompt templates (pre-seeded with `/review`, `/prd`, `/summary`, `/sql`, `/translate`) featuring `{{placeholder}}` auto-selection and optional preset `@Agent` / thinking-mode linkage.
- **Built-in Web Search & Webpage Fetch (zero DB migration)**: Built-in `web_search` (auto-routes across Tavily, Brave, Serper, or SearXNG with zero-key DuckDuckGo/Bing fallback) and `fetch_webpage` (async DNS & hop-by-hop redirect SSRF protection, boilerplate stripping, clean Markdown conversion with tables/code blocks, and offset pagination), controlled via a one-click composer toggle and per-agent runtime defaults.
- **Scheduled Automated Agent Tasks & Group Bot Webhooks (`/chat` + `/automations`)**: Create, query, modify, pause/resume, trigger, or delete scheduled agent tasks **directly via natural language in chat** (with inline quick-action cards, relative-delay support like *"in 10 minutes"*, and automatic `@Agent` inheritance) or via the `/automations` console; powered by built-in APScheduler (`Cron` / `Interval` / `Date`, single-flight overlap protection, fresh-session or fixed-session memory, unattended anti-recursion & no-interrupt guardrails) and rich formatted delivery to **Feishu / Lark** (Interactive Card + HMAC), **WeCom**, **DingTalk** (Markdown + HMAC), **Slack** (Blocks), or **Custom Webhooks** (`X-YPoint-Signature`) with SSRF validation, encrypted URLs/secrets, and `always` / `on_error` / `on_keyword` notify policies.

### 2. Long Documents, Multi-Format Knowledge Base & Vision OCR
- **Unified multi-format ingestion**: Native Markdown conversion for `.pdf` (PyMuPDF), `.docx`, `.pptx`, `.xlsx`, `.csv`, `.tsv`, `.html`, `.md`, and plain text — up to **50 MB / 500,000 characters** per file.
- **Section-indexed reading**: Long chat attachments automatically persist full-text sidecars and section outlines, exposing `get_attachment_outline`, `read_attachment_section`, `search_attachment`, and `ocr_attachment_pages` tools to agents.
- **Vision LLM OCR**: Detect scanned/image-only PDF pages and run OCR via any configured vision-capable model — both in chat attachments and knowledge base uploads.
- **Hybrid retrieval (`pgvector`)**: Combine keyword scoring with native PostgreSQL `pgvector` cosine distance (`<=>`) in production (with automatic cosine fallback in SQLite).

### 3. Anthropic-Standard Skills & Universal Artifact Preview
- **Standard Skill ZIP import**: Import industry-standard Skill bundles containing `SKILL.md`, `references/`, `assets/` (templates, schemas, examples), and executable `scripts/`.
- **Inline multi-format artifact preview**: Preview generated `.docx`, `.pdf`, `.pptx`, `.html`, `.xlsx`, `.csv`, images, Markdown, and code right inside the Studio Ink drawer, with authenticated downloads.

### 4. Custom Script Tools, MCP & OpenSandbox Governance
- **Custom `.py` / `.sh` tools**: Create, version, test-run, and bind custom script tools alongside **Streamable HTTP** and **stdio MCP** servers.
- **OpenSandbox container isolation**: Spin up ephemeral containers per execution and tear them down immediately after completion (or use lightweight local `subprocess` mode for dev).
- **Governance console (`/sandbox`) & pre-built business Python image**: Concurrency slot backpressure, container image allowlists (including the curated `yp-sandbox-py:3.12` preset built via `docker/sandbox-python/Dockerfile` and `bash scripts/build_sandbox_image.sh --mirror` with `pandas`, `openpyxl`, `python-docx`, `pypdf`, `httpx`, `matplotlib`, etc. pre-installed), per-user minute rate limits & daily quotas, one-click image warm-up, and persistent `yp_sandbox_audit` logs.

### 5. Built-in Analytics & Optional OTLP / Langfuse Export
- **Zero-extra-container analytics**: Built-in **Runs → Analytics & Eval** dashboard tracking run success rate, input/output/total tokens, avg/P95 latency, TTFT, model/agent/tool health, and recent user dislikes with one-click session jump-back.
- **Standard OpenTelemetry ready**: Keep `OTEL_ENABLED=False` for zero overhead, or configure OTLP / Langfuse credentials anytime to stream full PydanticAI spans and sync like/dislike feedback scores asynchronously.

### 6. Multi-Provider LLM Hub, Team Multi-User Isolation & Production Security
- **7 protocol integrations & automatic model fallback**: OpenAI, Anthropic, Google Gemini, DeepSeek, Azure OpenAI, AWS Bedrock, and OpenAI-Compatible gateways (Ollama, vLLM, Qwen, Moonshot, etc.) with model discovery, health checks, and per-agent automatic fallback (`fallback_model_uid`) on timeout, 429, or upstream errors.
- **OpenAI-compatible Agent Gateway (`/v1/models` & `/v1/chat/completions`)**: Expose every configured Y-Point agent (`yp-agent/<code>`) — complete with its knowledge bases, Skills, MCP tools, and subagents — to Cursor, Cherry Studio, Continue, or any OpenAI SDK using personal `yp_sk_` API keys (both streaming SSE with `reasoning_content`/`usage` and non-streaming modes).
- **Lightweight team multi-user & unified sharing**: Admin-only **User Management (`/users`)** console with instant session/API-key revocation on disable or password reset, self-service password change, strict per-user isolation across sessions/runs/runtime auto-matching, and admin-controlled **Team Sharing (`is_shared`)** across Providers, Tools, MCP Servers, Skills, and Knowledge Bases (read-only access with secret masking for members).
- **Security built in**: Fernet-encrypted provider & MCP credentials, HttpOnly Cookie session authentication, login brute-force rate limiting, credential-swap URL protection, DOMPurify preview sanitization, scoped `yp_sk_` personal API keys, and production debug/docs lockdown.

---

## Architecture

```mermaid
flowchart LR
    Browser["React 18 Studio Ink UI"] <-->|"HTTP / AG-UI SSE"| Proxy["Nginx / Vite Dev Proxy"]
    Proxy <--> API["FastAPI + PydanticAI Runtime"]
    API <--> DB[("PostgreSQL (pgvector) / SQLite")]
    API <--> Redis[("Redis (SSE Streams / Rate Limit / Cache)")]
    API --> LLM["LLM & Vision Providers (OpenAI / Anthropic / Gemini / Ollama ...)"]
    API --> MCP["MCP Servers (HTTP / stdio)"]
    API --> Sandbox["OpenSandbox Control Plane / Local Subprocess"]
    API --> Storage[("File & Artifact Storage (Uploads / Sidecars / Skills)")]
    API -.->|"Optional OTEL_ENABLED=True"| OTel["Langfuse / Arize Phoenix / OTLP Collector"]
```

---

## Quick Start

### Option A: Docker Compose (Recommended for Production)

Requires **Docker Engine / Desktop** and **Docker Compose v2**.

```bash
git clone https://github.com/ExileLine/y-point.git
cd y-point

# 1. Copy the production environment template
cp .env.docker.example .env.docker

# 2. Generate strong secrets and paste them into .env.docker
python3 -c 'import secrets; print("SECRET_KEY=" + secrets.token_urlsafe(48))'
python3 -c 'from cryptography.fernet import Fernet; print("CREDENTIAL_ENCRYPTION_KEY=" + Fernet.generate_key().decode())'
```

Edit `.env.docker` to set `SECRET_KEY`, `CREDENTIAL_ENCRYPTION_KEY`, and `POSTGRESQL_PASSWORD`, then start:

```bash
# Standard stack (PostgreSQL + pgvector + Redis + FastAPI + Nginx/React)
docker compose --env-file .env.docker up -d --build

# Or include the OpenSandbox container runtime (set SCRIPT_SANDBOX_MODE=opensandbox & OPENSANDBOX_API_KEY in .env.docker)
docker compose --profile opensandbox --env-file .env.docker up -d --build
```

Verify and open in your browser:

```bash
curl -fsS http://localhost:8080/api/v1/health
```

- **Web UI**: `http://localhost:8080` (configurable via `FRONTEND_PORT` in `.env.docker`)
- **Initial seed admin** (when `DEV_SEED_ENABLED=True`): `admin` / `admin123` — change the password and set `DEV_SEED_ENABLED=False` after first login.

> See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for HTTPS reverse-proxy setup, host Ollama connectivity (`host.docker.internal`), and production hardening.

---

### Option B: Local Development (Zero-Container SQLite)

Requires **Python 3.12+**, [`uv`](https://docs.astral.sh/uv/), and **Node.js 20+**.

```bash
git clone https://github.com/ExileLine/y-point.git
cd y-point

# 1. Backend setup & database migration
uv sync
cp .env.example .env.development
.venv/bin/alembic upgrade head
.venv/bin/python local_run.py
```

In a second terminal, start the React frontend:

```bash
cd web
npm install
npm run dev
```

- **Web UI**: `http://localhost:5173`
- **API Docs** (dev mode): `http://127.0.0.1:8000/docs`

---

## Optional OTLP / Langfuse Export

Y-Point's built-in **Runs → Analytics & Eval** dashboard works with zero extra containers. Whenever you want external trace analytics:

```bash
uv add opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
```

Then enable it in `.env.development` or `.env.docker`:

```env
OTEL_ENABLED=True
OTEL_SERVICE_NAME=y-point

# Option 1: Langfuse (auto-derives OTLP endpoint + Basic Auth + async feedback score sync)
LANGFUSE_HOST=https://cloud.langfuse.com
LANGFUSE_PUBLIC_KEY=pk-lf-xxxx
LANGFUSE_SECRET_KEY=sk-lf-xxxx

# Option 2: Arize Phoenix / Jaeger / Tempo / any OTLP collector
# OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:6006/v1/traces
```

---

## Project Structure & Documentation

```text
.
├── app/
│   ├── api/v1/          # FastAPI routers (AG-UI, sessions, teams, agents, tools, skills, KB, runs, sandbox, users)
│   ├── core/            # Config, auth, encryption, telemetry, middleware, lifespan
│   ├── models/          # SQLAlchemy 2.0 async models
│   ├── runtime/         # Multi-agent engine, Layer 1/2 routing, OpenSandbox & governance
│   └── services/        # Document/OCR ingestion, pgvector retrieval, analytics, artifacts
├── migrations/          # Alembic database migrations
├── web/                 # React 18 + TypeScript + Ant Design (Studio Ink UI)
├── tests/               # Pytest end-to-end runtime & API test suite
├── docs/                # Architecture, deployment, and engineering guidelines
└── docker-compose.yml   # Production Compose stack (with optional opensandbox profile)
```

| Document | Description |
| --- | --- |
| [Deployment Guide](docs/DEPLOYMENT.md) | Local dev, Docker Compose production setup, HTTPS & Ollama networking |
| [Multi-Agent Runtime Design](docs/MULTI_AGENT_RUNTIME_DESIGN.md) | Runtime execution model, delegation, AG-UI streaming, and Run Inspector |
| [Agent Config Design](docs/AGENT_CONFIG_DESIGN.md) | Agent, Tool, Skill, MCP, and Knowledge Base configuration contracts |
| [Backend Guidelines](docs/BACKEND_GUIDELINES.md) | FastAPI, SQLAlchemy 2.0 Async, Alembic, and Ruff coding standards |
| [Frontend Guidelines](docs/FRONTEND_GUIDELINES.md) | Studio Ink design tokens, TypeScript strictness, and React conventions |

---

## Contributing & License

Contributions, bug reports, and feature ideas are welcome via [GitHub Issues](https://github.com/ExileLine/y-point/issues) and Pull Requests. Please review [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) before submitting. Before opening a PR, verify locally:

```bash
.venv/bin/ruff check app tests
.venv/bin/pytest -q
npm --prefix web run typecheck && npm --prefix web run build
```

Y-Point is released under the [MIT License](LICENSE).

<div align="center">

If Y-Point helps your workflow, consider giving it a **Star** on GitHub!

</div>
