from functools import lru_cache

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings

REQUIRED_SCHEMA_REVISION = "0002_attempt_generation"


async def verify_app_role_privileges(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        row = (await connection.execute(text("""
            SELECT current_user <> 'reconcileos_app' AS wrong_user, r.rolsuper, r.rolbypassrls,
                pg_has_role(current_user, 'reconcileos_owner', 'MEMBER') AS is_owner,
                pg_has_role(current_user, 'reconcileos_migrator', 'MEMBER') AS is_migrator,
                pg_has_role(current_user, 'reconcileos_checkpoint', 'MEMBER') AS is_checkpoint,
                has_schema_privilege(current_user, 'langgraph_cp', 'USAGE') AS cp_usage,
                has_schema_privilege(current_user, 'langgraph_cp', 'CREATE') AS cp_create,
                has_schema_privilege(current_user, 'public', 'CREATE') AS public_create,
                EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'langgraph_cp'
                        AND ((c.relkind IN ('r', 'p', 'v', 'm', 'f')
                              AND (has_table_privilege(current_user, c.oid,
                                   'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
                                   OR has_any_column_privilege(current_user, c.oid,
                                   'SELECT, INSERT, UPDATE, REFERENCES')))
                             OR (c.relkind = 'S'
                                 AND has_sequence_privilege(current_user, c.oid,
                                     'USAGE, SELECT, UPDATE')))) AS cp_object_access,
                EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                        AND CASE
                            WHEN c.relname IN ('tenant_policies', 'contracts', 'contract_chunks',
                                               'exception_cases', 'idempotency_records', 'eval_runs')
                                THEN has_table_privilege(current_user, c.oid,
                                         'DELETE, TRUNCATE, REFERENCES, TRIGGER')
                                     OR has_any_column_privilege(current_user, c.oid, 'REFERENCES')
                            WHEN c.relname = 'audit_events'
                                THEN has_table_privilege(current_user, c.oid,
                                         'UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
                                     OR has_any_column_privilege(current_user, c.oid, 'UPDATE, REFERENCES')
                            WHEN c.relname = 'alembic_version'
                                THEN has_table_privilege(current_user, c.oid,
                                         'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
                                     OR has_any_column_privilege(current_user, c.oid,
                                         'INSERT, UPDATE, REFERENCES')
                            ELSE has_table_privilege(current_user, c.oid,
                                     'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
                                 OR has_any_column_privilege(current_user, c.oid,
                                     'SELECT, INSERT, UPDATE, REFERENCES')
                        END) AS excess_public_table_privs,
                EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public' AND c.relkind = 'S'
                        AND CASE
                            WHEN c.relname = 'audit_events_seq_id_seq'
                                THEN has_sequence_privilege(current_user, c.oid, 'UPDATE')
                            ELSE has_sequence_privilege(current_user, c.oid, 'USAGE, SELECT, UPDATE')
                        END) AS excess_public_seq_privs,
                EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname IN ('public', 'langgraph_cp')
                        AND c.relowner = r.oid) AS owns_objects
            FROM pg_roles r WHERE r.rolname = current_user
        """))).one()
        if any(row):
            raise RuntimeError("Unsafe application database role")


async def verify_app_storage_ready(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        has_vector = (await connection.execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
        ))).scalar_one()
        if not has_vector:
            raise RuntimeError("vector extension is unavailable")
        revisions = list((await connection.execute(text(
            "SELECT version_num FROM public.alembic_version"
        ))).scalars().all())
        if revisions != [REQUIRED_SCHEMA_REVISION]:
            raise RuntimeError("Business schema revision mismatch")
        ready = (await connection.execute(text("""
            SELECT has_schema_privilege(current_user, 'public', 'USAGE')
                AND (SELECT count(*) = 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname = 'tenants')
                AND (SELECT count(*) = 6 AND bool_and(
                     c.relrowsecurity AND c.relforcerowsecurity AND
                     has_table_privilege(current_user, c.oid, 'SELECT') AND
                     has_table_privilege(current_user, c.oid, 'INSERT') AND
                     has_table_privilege(current_user, c.oid, 'UPDATE'))
                     FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                     AND c.relname IN ('tenant_policies', 'contracts', 'contract_chunks',
                                       'exception_cases', 'idempotency_records', 'eval_runs'))
                AND (SELECT count(*) = 1 AND bool_and(
                     c.relrowsecurity AND c.relforcerowsecurity AND
                     has_table_privilege(current_user, c.oid, 'SELECT') AND
                     has_table_privilege(current_user, c.oid, 'INSERT'))
                     FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                     AND c.relname = 'audit_events')
                AND EXISTS (
                     SELECT 1 FROM pg_attribute a
                     JOIN pg_class c ON c.oid = a.attrelid
                     JOIN pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = 'public' AND c.relname = 'idempotency_records'
                     AND a.attname = 'attempt_generation' AND NOT a.attisdropped AND a.attnotnull)
                AND (SELECT count(*) = 1 AND bool_and(
                     has_sequence_privilege(current_user, c.oid, 'USAGE') AND
                     has_sequence_privilege(current_user, c.oid, 'SELECT'))
                     FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = 'public' AND c.relkind = 'S'
                     AND c.relname = 'audit_events_seq_id_seq')
                AND (SELECT count(*) = 1 AND bool_and(
                     has_function_privilege(current_user, p.oid, 'EXECUTE'))
                     FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                     WHERE n.nspname = 'public' AND p.proname = 'get_demo_tenants')
        """))).scalar_one()
        if not ready:
            raise RuntimeError("Business storage is not ready")
        await connection.execute(text("SELECT 1 FROM public.exception_cases LIMIT 1"))
        await connection.execute(text(
            "SELECT 1 FROM public.idempotency_records WHERE attempt_generation >= 1 LIMIT 1"
        ))


@lru_cache
def get_engine() -> AsyncEngine:
    return create_async_engine(get_settings().database_url_app, pool_pre_ping=True)


@lru_cache
def get_session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)
