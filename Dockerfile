FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_SYSTEM_PYTHON=1

WORKDIR /app

# Install curl for container healthcheck and uv for fast dependency installation.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv

# Copy dependency manifest first to leverage Docker layer cache.
COPY pyproject.toml uv.lock* ./
RUN uv pip install --system -r pyproject.toml

# Copy application source and Alembic migrations.
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini
COPY scripts/docker_entrypoint.sh ./scripts/docker_entrypoint.sh

RUN groupadd --system ypoint \
    && useradd --system --gid ypoint --home-dir /app --shell /usr/sbin/nologin ypoint \
    && chmod +x /app/scripts/docker_entrypoint.sh \
    && mkdir -p /app/storage/uploads /app/storage/artifacts /app/logs \
    && chown -R ypoint:ypoint /app

USER ypoint

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8000/api/v1/health || exit 1

ENTRYPOINT ["/app/scripts/docker_entrypoint.sh"]
