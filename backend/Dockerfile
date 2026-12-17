# syntax=docker/dockerfile:1

# Backend image: FastAPI + uvicorn, dependencies installed by uv from uv.lock.
# Build from the repository root with `docker compose build backend`.

# -----------------------------------------------------------------------------
# Builder: resolve the locked dependencies into /app/.venv
# -----------------------------------------------------------------------------
FROM python:3.11-slim-bookworm AS builder

COPY --from=ghcr.io/astral-sh/uv:0.12.23 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Dependencies first so this layer is cached until uv.lock changes.
# README.md is required because pyproject.toml sets `readme`.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project

# Project source. The dev extra (pytest, ruff, ...) is not installed.
COPY app ./app
COPY alembic.ini refresh_regulations.py reindex_existing_regulations.py seed_sample_regulations.py ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-editable

# -----------------------------------------------------------------------------
# Runtime
# -----------------------------------------------------------------------------
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/app /app/app
COPY --from=builder /app/alembic.ini /app/refresh_regulations.py /app/reindex_existing_regulations.py /app/seed_sample_regulations.py /app/

# Upload and call-log directories. Named volumes mounted here inherit this
# ownership, so the non-root user can write to them.
RUN mkdir -p /app/var/object_storage /app/logs \
    && chown -R 10001:10001 /app/var /app/logs

COPY --chmod=755 docker-entrypoint.sh /app/docker-entrypoint.sh

USER 10001

EXPOSE 8000

# slim has no curl; use the venv python.
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

ENTRYPOINT ["/app/docker-entrypoint.sh"]
# One uvicorn process: Run Analysis jobs and their status (app/services/analysis_jobs.py)
# live in its memory, so a second worker would not see them. No --reload.
# X-Forwarded-* headers are trusted only from 127.0.0.1 (uvicorn default), so
# a client cannot choose the IP that appears in the access log. The log shows
# the frontend container as the client.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
