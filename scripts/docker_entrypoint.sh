#!/usr/bin/env bash
set -euo pipefail

# Ensure app/core/config.py resolve_env_files() finds an env file when running purely from Docker env vars.
ENV_NAME="${FAST_API_ENV:-${ENV:-production}}"
export FAST_API_ENV="${ENV_NAME}"
if [ -z "${ENV_FILE:-}" ] && [ ! -f "/app/.env" ] && [ ! -f "/app/.env.${ENV_NAME}" ]; then
  touch "/app/.env.${ENV_NAME}"
fi

# Ensure upload/artifact storage directories exist.
mkdir -p /app/storage/uploads /app/storage/artifacts /app/logs

if [ "${AUTO_MIGRATE:-true}" = "true" ]; then
  echo "[y-point] Running Alembic database migrations..."
  alembic upgrade head
fi

case "${DEV_SEED_ENABLED:-False}" in
  true|True|TRUE|1)
    echo "[y-point] Seeding default admin & coordinator agent..."
    python3 -c "import asyncio; from app.db.session import AsyncSessionLocal; from app.services.system.seed_service import seed_dev_defaults, ensure_default_coordinator_agent
async def main():
    async with AsyncSessionLocal() as db:
        await seed_dev_defaults(db)
        await ensure_default_coordinator_agent(db)
asyncio.run(main())"
    ;;
esac

echo "[y-point] Starting Uvicorn on 0.0.0.0:${RUN_PORT:-8000} (workers=${UVICORN_WORKERS:-2})..."
exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "${RUN_PORT:-8000}" \
  --workers "${UVICORN_WORKERS:-2}" \
  --proxy-headers
