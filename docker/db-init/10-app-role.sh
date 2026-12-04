#!/bin/sh
# Runs once, as the PostgreSQL superuser, when the pgdata volume is empty
# (official postgres image: /docker-entrypoint-initdb.d).
#
# Creates the extensions the app needs (only a superuser can create "vector")
# and a plain login role that owns POSTGRES_DB. The backend connects as that
# role, so it has no superuser rights. Migration 0001 uses
# CREATE EXTENSION IF NOT EXISTS, which is a no-op once the extensions exist.
set -eu

: "${POSTGRES_APP_USER:?POSTGRES_APP_USER is not set}"
: "${POSTGRES_APP_PASSWORD:?POSTGRES_APP_PASSWORD is not set}"

if [ "$POSTGRES_APP_USER" = "$POSTGRES_USER" ]; then
    echo "POSTGRES_APP_USER must differ from POSTGRES_USER (the superuser)" >&2
    exit 1
fi

# Values are passed as psql variables and quoted by psql (:"ident", :'literal').
psql -v ON_ERROR_STOP=1 \
    --username "$POSTGRES_USER" \
    --dbname "$POSTGRES_DB" \
    -v app_user="$POSTGRES_APP_USER" \
    -v app_password="$POSTGRES_APP_PASSWORD" \
    -v db_name="$POSTGRES_DB" <<'EOSQL'
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE ROLE :"app_user" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'app_password';
ALTER DATABASE :"db_name" OWNER TO :"app_user";
ALTER SCHEMA public OWNER TO :"app_user";
EOSQL
