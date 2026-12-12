# Contributing to Y-Point

Thank you for your interest in contributing to **Y-Point**! Contributions of all kinds — bug fixes, features, Skills, documentation improvements, and issue reports — are warmly welcome.

## Development Setup

1. Fork the repository and clone your fork:
   ```bash
   git clone https://github.com/<your-username>/y-point.git
   cd y-point
   ```
2. Set up the Python backend (Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)):
   ```bash
   uv sync --dev
   cp .env.example .env.development
   .venv/bin/alembic upgrade head
   .venv/bin/python local_run.py
   ```
3. Set up the React frontend (Node.js 20+ and `pnpm` or `npm`):
   ```bash
   cd web
   pnpm install
   pnpm run dev
   ```

## Coding Standards

- **Backend**: Follow [docs/BACKEND_GUIDELINES.md](docs/BACKEND_GUIDELINES.md) — Python 3.12+ type annotations, SQLAlchemy 2.0 async patterns, Alembic migrations for schema changes, and Ruff formatting/linting (`line-length = 160`).
- **Frontend**: Follow [docs/FRONTEND_GUIDELINES.md](docs/FRONTEND_GUIDELINES.md) — strict TypeScript (`noUnusedLocals`, `noUnusedParameters`), Studio Ink design tokens, and `App.useApp()` for Ant Design notifications/modals.

## Before Opening a Pull Request

Please run the full local verification suite and confirm everything passes:

```bash
# Backend lint & tests
.venv/bin/ruff check .
REDIS_ENABLED=False .venv/bin/pytest -q

# Frontend typecheck & production build
npm --prefix web run typecheck && npm --prefix web run build
```

## Pull Request Guidelines

- Keep PRs focused on a single feature, fix, or refactoring goal.
- Include unit or integration tests for new endpoints, runtime behaviors, or bug fixes.
- Never commit `.env.*` secrets, local SQLite `.db` files, or private uploaded files.
- Use clear commit messages (Conventional Commits style such as `feat:`, `fix:`, `docs:`, `chore:`).
