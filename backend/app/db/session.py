from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.engine import get_session_factory


@asynccontextmanager
async def tenant_session(
    tenant_id: UUID | str,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> AsyncIterator[AsyncSession]:
    tid = str(UUID(str(tenant_id)))
    factory = session_factory or get_session_factory()
    async with factory() as session, session.begin():
        await session.execute(
            text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": tid}
        )
        await session.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
        yield session


async def get_demo_tenants(
    *, session_factory: async_sessionmaker[AsyncSession] | None = None
) -> list[dict[str, object]]:
    factory = session_factory or get_session_factory()
    async with factory() as session, session.begin():
        result = await session.execute(text("SELECT * FROM public.get_demo_tenants()"))
        return [dict(row) for row in result.mappings()]
