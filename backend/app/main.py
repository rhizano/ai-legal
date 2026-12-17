"""FastAPI application entry point.

Creates and configures the FastAPI app via an application factory so tests can
instantiate isolated instances. The health-check, ingestion, regulation (Status
version-control), Legal_Knowledge_API configuration, Approved_Document,
Precedent, knowledge repository search, Contract_Document upload, and
Document_Category taxonomy configuration, the side-by-side Document Review
(``GET /contracts/{id}/review`` + ``PATCH /findings/{id}``), and the multi-team
Validation Workflow (``POST /findings/{id}/validation``,
``POST /findings/{id}/feedback``, ``POST /redlines/{id}/decision``), and the
Approval Summary (``GET /contracts/{id}/approval-summary`` +
``POST /contracts/{id}/approval-decision``), and the Reporting / Dashboard KPI
(``GET /dashboard/kpi``) and its report export (``POST /reports/kpi/export``)
routers are wired here; further domain routers are added in later tasks.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.admin import router as admin_router
from app.api.approval import router as approval_router
from app.api.approved_documents import router as approved_documents_router
from app.api.auth import router as auth_router
from app.api.audit_report import router as audit_report_router
from app.api.contracts import router as contracts_router
from app.api.dashboard import router as dashboard_router
from app.api.findings import router as findings_router
from app.api.health import router as health_router
from app.api.ingestion import router as ingestion_router
from app.api.knowledge import router as knowledge_router
from app.api.legal_knowledge_api import router as legal_knowledge_api_router
from app.api.precedents import router as precedents_router
from app.api.regulations import router as regulations_router
from app.api.reports import router as reports_router
from app.api.taxonomy import router as taxonomy_router
from app.api.validation import findings_router as validation_findings_router
from app.api.validation import redlines_router as validation_redlines_router
from app.auth.dev_seed import seed_dev_auth
from app.config import get_settings
from app.db import get_session_factory
from app.services.legal_knowledge_api import (
    LegalKnowledgeApiConfigInput,
    seed_config_if_empty,
)

logger = logging.getLogger(__name__)


def _seed_legal_knowledge_api_config() -> None:
    """Load the Aturan.org MCP settings from `.env` into an empty database.

    The key in `.env` is otherwise unused: the MCP client reads only the stored
    config row. Without this, a fresh database (e.g. a new Docker volume) runs
    analysis with no regulation grounding. Failures are logged, not raised, so
    the app still starts.
    """
    llm = get_settings().llm
    if not llm.legal_knowledge_api_key:
        return
    session = get_session_factory()()
    try:
        seeded = seed_config_if_empty(
            session,
            config=LegalKnowledgeApiConfigInput(
                endpoint=llm.legal_knowledge_api_endpoint,
                api_key=llm.legal_knowledge_api_key,
                rate_limit_per_sec=llm.legal_knowledge_api_rate_limit_per_sec,
                timeout_seconds=llm.legal_knowledge_api_timeout_seconds,
                max_retries=llm.legal_knowledge_api_max_retries,
                batch_max_items=llm.legal_knowledge_api_batch_max_items,
            ),
        )
        if seeded:
            logger.info("Legal_Knowledge_API config seeded from .env")
    except Exception:
        logger.exception("Could not seed Legal_Knowledge_API config from .env")
    finally:
        session.close()


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    _seed_legal_knowledge_api_config()
    yield



def create_app() -> FastAPI:
    """Application factory."""
    settings = get_settings()

    # Development-only: register static bearer tokens so the UI / manual testing
    # can authenticate without an external IdP. No-op outside development.
    seed_dev_auth(settings)

    # Install a durable, filesystem-backed object store when a directory is
    # configured so original uploaded bytes survive a server restart (required
    # for the upload → later analyze flow). Without this the process-local
    # in-memory store loses bytes on restart.
    if settings.object_storage_dir:
        from app.services.object_storage import (
            FileSystemObjectStorage,
            set_object_storage,
        )

        set_object_storage(FileSystemObjectStorage(settings.object_storage_dir))

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        debug=settings.debug,
        lifespan=_lifespan,
    )

    # Add CORS middleware to allow browser requests from the frontend
    # (preflight OPTIONS requests and actual cross-origin requests).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # Allow all origins (safe in development; restrict in production)
        allow_credentials=True,
        allow_methods=["*"],  # Allow all methods (GET, POST, PUT, DELETE, PATCH, OPTIONS, etc.)
        allow_headers=["*"],  # Allow all headers (including Authorization)
        # Response headers the browser JS is allowed to read on file downloads:
        # the suggested filename and whether original formatting was preserved.
        expose_headers=["Content-Disposition", "X-Formatting-Preserved"],
    )

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(ingestion_router)
    app.include_router(regulations_router)
    app.include_router(legal_knowledge_api_router)
    app.include_router(approved_documents_router)
    app.include_router(precedents_router)
    app.include_router(knowledge_router)
    app.include_router(contracts_router)
    app.include_router(findings_router)
    app.include_router(taxonomy_router)
    app.include_router(validation_findings_router)
    app.include_router(validation_redlines_router)
    app.include_router(approval_router)
    app.include_router(audit_report_router)
    app.include_router(dashboard_router)
    app.include_router(reports_router)

    @app.get("/", include_in_schema=False)
    def root() -> dict[str, str]:
        return {"name": settings.app_name, "version": __version__}

    return app


app = create_app()
