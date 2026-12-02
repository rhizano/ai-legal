"""Database engine and session management with dependency injection.

Provides a SQLAlchemy engine/session factory and a FastAPI dependency
(``get_db``) that yields a scoped session per request and guarantees cleanup.
Model definitions and migrations are added in later tasks (Task 2); this module
only establishes the session plumbing the rest of the app depends on.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models (populated in Task 2)."""


def _build_engine():
    settings = get_settings()
    return create_engine(
        settings.database.url,
        echo=settings.database.echo,
        pool_size=settings.database.pool_size,
        max_overflow=settings.database.max_overflow,
        pool_pre_ping=True,
        future=True,
        # Fail fast instead of blocking on the OS-level TCP timeout when no
        # database is reachable (keeps the health check responsive before a
        # database is provisioned). psycopg honors libpq's connect_timeout.
        connect_args={"connect_timeout": 2},
    )


# Lazily-initialized engine/session factory so importing this module does not
# require a live database (important for config-only tests and health checks).
_engine = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine():
    """Return the process-wide SQLAlchemy engine, creating it on first use."""
    global _engine
    if _engine is None:
        _engine = _build_engine()
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    """Return the process-wide session factory, creating it on first use."""
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            class_=Session,
        )
    return _SessionLocal


def get_db() -> Iterator[Session]:
    """FastAPI dependency that yields a database session and closes it.

    Usage::

        @router.get("/things")
        def list_things(db: Session = Depends(get_db)):
            ...
    """
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
