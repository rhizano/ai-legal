# Backend — Legal Document Review & Compliance Checker

FastAPI backend and RAG orchestration layer.

## Stack
- Python 3.11+ / FastAPI
- SQLAlchemy 2.x + PostgreSQL + pgvector (`vector`) and `pg_trgm` extensions
- pytest + Hypothesis for testing
- `uv` for dependency management (Poetry-compatible `pyproject.toml`)

## Setup

```bash
# from backend/
uv sync --extra dev          # install runtime + dev dependencies
cp .env.example .env         # configure environment (Windows: copy)
```

Edit `.env`: point `DB_*` at your PostgreSQL and choose providers via
`LLM_PROVIDER` / `EMBEDDING_PROVIDER` (see the root README for the provider
table and the mixed cloud-LLM + local-embedding example).

## Database migrations

The schema (extensions, Knowledge_Base, review flow, Audit_Log, hybrid
search index) is managed with Alembic. Apply all migrations before first run:

```bash
uv run alembic upgrade head
```

The DB URL is resolved at runtime from `Settings` (env-driven), not hard-coded
in `alembic.ini`. Requires a reachable PostgreSQL with rights to create the
`vector` + `pg_trgm` extensions (migration `0001`).

## Run

```bash
uv run uvicorn app.main:app --reload
# health check: http://localhost:8000/health
# API docs:     http://localhost:8000/docs
```

## Deployment modes and providers (Requirement 21)
- `APP_DEPLOYMENT_MODE` sets the default provider: `on_cloud` -> `vertex_ai`,
  `on_prem` -> `ollama`.
- Override per task with `LLM_PROVIDER` and `EMBEDDING_PROVIDER`, each one of
  `vertex_ai | gemini_api | deepseek | ollama` (they are independent).
- ZDR is enforced per task: a cloud provider (`vertex_ai`/`gemini_api`/`deepseek`)
  may receive Contract_Document content only when
  `LLM_ZERO_DATA_RETENTION_CONFIRMED=true`; the local `ollama` provider never
  transmits content. See the root README for the provider table + examples.

## Test & lint

```bash
uv run pytest
uv run ruff check .
```

## Layout
```
app/
  config.py      # settings, providers (vertex_ai/gemini_api/deepseek/ollama), ZDR, DB/LLM endpoints
  db.py          # engine + session factory + get_db dependency
  main.py        # FastAPI app factory
  api/health.py  # health-check endpoint
tests/           # pytest + Hypothesis
```
