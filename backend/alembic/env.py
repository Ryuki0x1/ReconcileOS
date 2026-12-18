import asyncio

from sqlalchemy import pool, text
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from app.config import get_migration_settings
from app.db.models import metadata

config = context.config
target_metadata = metadata


def migrate(connection: object) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    migrator_url = get_migration_settings().database_url_migrator
    if not migrator_url:
        raise ValueError("DATABASE_URL_MIGRATOR must be configured")
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = migrator_url
    engine = async_engine_from_config(
        section, prefix="sqlalchemy.", poolclass=pool.NullPool
    )
    async with engine.connect() as connection:
        await connection.execute(text("SET ROLE reconcileos_owner"))
        await connection.commit()
        await connection.run_sync(migrate)
    await engine.dispose()


def run_offline() -> None:
    migrator_url = get_migration_settings().database_url_migrator
    if not migrator_url:
        raise ValueError("DATABASE_URL_MIGRATOR must be configured")
    context.configure(
        url=migrator_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.execute("SET ROLE reconcileos_owner")
        context.run_migrations()


if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_async_migrations())
