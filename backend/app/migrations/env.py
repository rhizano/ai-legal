"""Alembic environment.

Connectivity and metadata are wired to the application so migrations use a
single source of truth:

- The database URL comes from ``app.config.get_settings().database.url`` (the
  same environment-driven Settings the app uses at runtime).
- ``target_metadata`` is ``app.db.Base.metadata`` so that autogenerate (used
  from Task 2.2 onward) can diff ORM models against the live schema.

Model modules are imported for their side effect of registering tables on
``Base.metadata``. No domain tables exist yet (Task 2.1 only enables
extensions), so the import block is defensive: it tolerates the models package
not existing yet and will pick up models once Task 2.2/2.3 add them.
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import get_settings
from app.db import Base

# Alembic Config object providing access to values in alembic.ini.
config = context.config

# Configure Python logging from the ini file, when present.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Inject the runtime database URL so alembic.ini needs no hardcoded credentials.
config.set_main_option("sqlalchemy.url", get_settings().database.url)


def _import_models() -> None:
    """Import ORM models so they register on ``Base.metadata``.

    Tables are added in Task 2.2/2.3. Until then there may be no ``app.models``
    package; swallow the import error so this environment stays usable for the
    extension-only baseline migration.
    """
    try:
        import app.models  # noqa: F401
    except ModuleNotFoundError:
        pass


_import_models()

# Metadata used by autogenerate to detect schema changes.
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (emit SQL without a DBAPI connection)."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode against a live database connection."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
