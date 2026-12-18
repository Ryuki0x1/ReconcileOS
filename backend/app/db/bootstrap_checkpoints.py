import asyncio

from psycopg import AsyncConnection

from app.config import get_migration_settings
from app.db.checkpoint import checkpoint_saver


async def bootstrap() -> None:
    ddl_url = get_migration_settings().database_url_checkpoint_ddl
    if not ddl_url:
        raise ValueError("DATABASE_URL_CHECKPOINT_DDL must be configured")
    async with checkpoint_saver(ddl=True) as saver:
        await saver.setup()
    async with await AsyncConnection.connect(ddl_url, autocommit=True) as connection:
        await connection.execute("SET ROLE reconcileos_owner")
        await connection.execute(
            "GRANT USAGE ON SCHEMA langgraph_cp TO reconcileos_checkpoint"
        )
        await connection.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA langgraph_cp TO reconcileos_checkpoint"
        )
        await connection.execute(
            "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA langgraph_cp TO reconcileos_checkpoint"
        )


if __name__ == "__main__":
    asyncio.run(bootstrap())
