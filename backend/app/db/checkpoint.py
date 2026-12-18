import hashlib
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from app.config import get_migration_settings, get_settings


async def verify_checkpoint_role_privileges(connection: AsyncConnection[Any]) -> None:
    cursor = await connection.execute("""
        SELECT current_user <> 'reconcileos_checkpoint' AS wrong_user,
            r.rolsuper, r.rolbypassrls,
            pg_has_role(current_user, 'reconcileos_owner', 'MEMBER') AS is_owner,
            pg_has_role(current_user, 'reconcileos_migrator', 'MEMBER') AS is_migrator,
            pg_has_role(current_user, 'reconcileos_app', 'MEMBER') AS is_app,
            has_schema_privilege(current_user, 'public', 'USAGE') AS public_usage,
            has_schema_privilege(current_user, 'public', 'CREATE') AS public_create,
            has_schema_privilege(current_user, 'langgraph_cp', 'CREATE') AS cp_create,
            EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname IN ('public', 'langgraph_cp')
                    AND c.relowner = r.oid) AS owns_objects,
            EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                    AND (has_table_privilege(current_user, c.oid,
                         'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
                         OR has_any_column_privilege(current_user, c.oid,
                         'SELECT, INSERT, UPDATE, REFERENCES'))) AS public_access,
            EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relkind = 'S'
                    AND has_sequence_privilege(current_user, c.oid,
                        'USAGE, SELECT, UPDATE')) AS public_sequence_access,
            EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                    JOIN pg_roles o ON o.oid = p.proowner
                    WHERE n.nspname = 'public' AND o.rolname = 'reconcileos_owner'
                    AND has_function_privilege(current_user, p.oid,
                        'EXECUTE')) AS public_function_access
        FROM pg_roles r WHERE r.rolname = current_user
    """)
    row = await cursor.fetchone()
    if row is None or any(row.values() if isinstance(row, dict) else row):
        raise RuntimeError("Unsafe checkpoint database role")


async def verify_checkpoint_storage_ready(connection: AsyncConnection[Any]) -> None:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    expected_version = len(AsyncPostgresSaver.MIGRATIONS) - 1
    cursor = await connection.execute("""
        SELECT has_schema_privilege(current_user, 'langgraph_cp', 'USAGE')
            AND (SELECT count(*) = 4 AND bool_and(
                has_table_privilege(current_user, c.oid, 'SELECT') AND
                has_table_privilege(current_user, c.oid, 'INSERT') AND
                has_table_privilege(current_user, c.oid, 'UPDATE') AND
                has_table_privilege(current_user, c.oid, 'DELETE'))
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'langgraph_cp' AND c.relkind IN ('r', 'p')
                AND c.relname IN ('checkpoints', 'checkpoint_blobs',
                                  'checkpoint_writes', 'checkpoint_migrations'))
            AND COALESCE((SELECT bool_and(
                has_sequence_privilege(current_user, c.oid, 'USAGE') AND
                has_sequence_privilege(current_user, c.oid, 'SELECT'))
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'langgraph_cp' AND c.relkind = 'S'), true) AS ready
    """)
    row = await cursor.fetchone()
    if row is None or not (row["ready"] if isinstance(row, dict) else row[0]):
        raise RuntimeError("Checkpoint storage is not ready")
    version_cursor = await connection.execute(
        "SELECT max(v) AS max_version FROM langgraph_cp.checkpoint_migrations"
    )
    version_row = await version_cursor.fetchone()
    max_version = (
        version_row["max_version"]
        if isinstance(version_row, dict)
        else (version_row[0] if version_row is not None else None)
    )
    if (
        max_version is None
        or not isinstance(max_version, int)
        or max_version < expected_version
    ):
        raise RuntimeError("Checkpoint schema migration is incomplete")
    await connection.execute(
        "SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, "
        "type, checkpoint, metadata FROM langgraph_cp.checkpoints LIMIT 0"
    )
    await connection.execute(
        "SELECT thread_id, checkpoint_ns, channel, version, type, blob "
        "FROM langgraph_cp.checkpoint_blobs LIMIT 0"
    )
    await connection.execute(
        "SELECT thread_id, checkpoint_ns, checkpoint_id, task_id, idx, "
        "channel, type, blob, task_path FROM langgraph_cp.checkpoint_writes LIMIT 0"
    )


class CheckpointWriterBusy(Exception):
    """Another connection owns this workflow's checkpoint writer lock."""


def _writer_lock_key(thread_id: str) -> int:
    digest = hashlib.sha256(b"reconcileos-checkpoint-writer\0" + thread_id.encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@asynccontextmanager
async def checkpoint_saver(
    *, ddl: bool = False, exclusive_thread_id: str | None = None
) -> AsyncIterator["AsyncPostgresSaver"]:
    if ddl and exclusive_thread_id is not None:
        raise ValueError("exclusive writer locking is only available for runtime savers")
    if exclusive_thread_id == "":
        raise ValueError("exclusive thread ID must not be empty")
    if ddl:
        mig_settings = get_migration_settings()
        strict_msgpack = mig_settings.langgraph_strict_msgpack
        url = mig_settings.database_url_checkpoint_ddl
        missing_msg = "DATABASE_URL_CHECKPOINT_DDL must be configured"
    else:
        settings = get_settings()
        strict_msgpack = settings.langgraph_strict_msgpack
        url = settings.database_url_checkpoint
        missing_msg = "DATABASE_URL_CHECKPOINT must be configured"
    if not strict_msgpack:
        raise ValueError("strict checkpoint deserialization is required")
    if not url:
        raise ValueError(missing_msg)
    os.environ["LANGGRAPH_STRICT_MSGPACK"] = "true"
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
    async with await AsyncConnection.connect(
        url, autocommit=True, prepare_threshold=0, row_factory=dict_row
    ) as connection:
        if ddl:
            await connection.execute("SET ROLE reconcileos_owner")
        else:
            await verify_checkpoint_role_privileges(connection)
        await connection.execute("SET search_path TO langgraph_cp, pg_catalog")
        if exclusive_thread_id is not None:
            cursor = await connection.execute(
                "SELECT pg_try_advisory_lock(%s) AS acquired",
                (_writer_lock_key(exclusive_thread_id),),
            )
            row = await cursor.fetchone()
            if row is None or not row["acquired"]:
                raise CheckpointWriterBusy("Checkpoint writer is busy; retry later")
        # The saver and session lock share this connection. Closing it releases the lock,
        # including on exceptions and connection loss.
        yield AsyncPostgresSaver(
            connection, serde=JsonPlusSerializer(allowed_msgpack_modules=None)
        )
