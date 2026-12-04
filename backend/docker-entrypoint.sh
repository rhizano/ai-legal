#!/bin/sh
# Container entrypoint for the backend.
#
# Migrations must run before the app starts: the app expects the schema at
# head, and migration 0001 creates the vector and pg_trgm extensions (the
# compose POSTGRES_USER is a superuser, so this works on a fresh database).
# Set RUN_MIGRATIONS=false to skip them, for example in a one-off
# `docker compose run` of a maintenance script.
set -eu

if [ "${RUN_MIGRATIONS:-true}" = "true" ]; then
    # alembic.ini uses the relative path app/migrations.
    cd /app
    alembic upgrade head
fi

exec "$@"
