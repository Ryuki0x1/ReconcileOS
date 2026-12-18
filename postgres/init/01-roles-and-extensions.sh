#!/bin/sh
set -eu
: "${MIGRATOR_DB_PASSWORD:?MIGRATOR_DB_PASSWORD must be set}"
: "${APP_DB_PASSWORD:?APP_DB_PASSWORD must be set}"
: "${CHECKPOINT_DB_PASSWORD:?CHECKPOINT_DB_PASSWORD must be set}"
psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -v ON_ERROR_STOP=1 \
  -v migrator_pw="$MIGRATOR_DB_PASSWORD" -v app_pw="$APP_DB_PASSWORD" \
  -v checkpoint_pw="$CHECKPOINT_DB_PASSWORD" <<'SQL'
CREATE EXTENSION IF NOT EXISTS vector;
SELECT 'CREATE ROLE reconcileos_owner NOLOGIN NOSUPERUSER BYPASSRLS'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'reconcileos_owner') \gexec
SELECT format('CREATE ROLE reconcileos_migrator LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD %L', :'migrator_pw')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'reconcileos_migrator') \gexec
SELECT format('CREATE ROLE reconcileos_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD %L', :'app_pw')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'reconcileos_app') \gexec
SELECT format('CREATE ROLE reconcileos_checkpoint LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD %L', :'checkpoint_pw')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'reconcileos_checkpoint') \gexec
GRANT reconcileos_owner TO reconcileos_migrator;
ALTER SCHEMA public OWNER TO reconcileos_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO reconcileos_app;
REVOKE ALL ON SCHEMA public FROM reconcileos_checkpoint;
CREATE SCHEMA IF NOT EXISTS langgraph_cp AUTHORIZATION reconcileos_owner;
ALTER SCHEMA langgraph_cp OWNER TO reconcileos_owner;
REVOKE ALL ON SCHEMA langgraph_cp FROM PUBLIC, reconcileos_app;
SQL
