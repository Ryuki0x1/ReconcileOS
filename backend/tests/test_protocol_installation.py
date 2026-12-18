import asyncio
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.engine import verify_app_role_privileges, verify_app_storage_ready

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_installation_epoch_lifecycle(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import get_settings
    from app.db.engine import get_engine
    from app.main import app as web_app

    for name, value in integration_urls.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    get_engine.cache_clear()
    app = create_async_engine(integration_urls["DATABASE_URL_APP"])
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    checkpoint = create_async_engine(integration_urls["DATABASE_URL_CHECKPOINT"].replace(
        "postgresql://", "postgresql+psycopg://", 1
    ))

    def migrate(*args: str) -> None:
        subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "APP_ENV": "local", **integration_urls}, check=True,
        )

    try:
        async with web_app.router.lifespan_context(web_app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=web_app), base_url="http://test"
        ) as client:
            assert (await client.get("/readyz")).status_code == 200
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(text("GRANT UPDATE ON public.protocol_installation TO reconcileos_app"))
        try:
            with pytest.raises(RuntimeError, match="Unsafe application"):
                async with web_app.router.lifespan_context(web_app):
                    pass
        finally:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(text("REVOKE UPDATE ON public.protocol_installation FROM reconcileos_app"))
        await verify_app_role_privileges(app)
        await verify_app_storage_ready(app)
        async with app.connect() as conn:
            original = (await conn.execute(text("SELECT epoch FROM public.protocol_installation"))).scalar_one()
            assert isinstance(original, UUID)
        for sql in (
            "INSERT INTO public.protocol_installation VALUES (true, gen_random_uuid())",
            "UPDATE public.protocol_installation SET epoch = gen_random_uuid()",
            "DELETE FROM public.protocol_installation",
        ):
            async with app.connect() as conn:
                with pytest.raises(DBAPIError):
                    await conn.execute(text(sql))
        async with checkpoint.connect() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text("SELECT * FROM public.protocol_installation"))
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(text("DELETE FROM public.protocol_installation"))
        with pytest.raises(RuntimeError, match="Protocol installation"):
            await verify_app_storage_ready(app)
        migrate("downgrade", "0006_erp_writer_protocol")
        with pytest.raises(RuntimeError, match="revision mismatch"):
            await verify_app_storage_ready(app)
        async with app.connect() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text("SELECT epoch FROM public.protocol_installation"))
        migrate("upgrade", "head")
        await verify_app_storage_ready(app)
        async with app.connect() as conn:
            assert (await conn.execute(text("SELECT epoch FROM public.protocol_installation"))).scalar_one() != original
    finally:
        migrate("upgrade", "head")
        await app.dispose()
        await admin.dispose()
        await checkpoint.dispose()
        await get_engine().dispose()
        get_engine.cache_clear()
        get_settings.cache_clear()


async def test_readyz_during_real_downgrade(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import get_settings
    from app.db.engine import get_engine
    from app.main import app as web_app

    for name, value in integration_urls.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    get_engine.cache_clear()
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    process: asyncio.subprocess.Process | None = None
    ready_task: asyncio.Task[httpx.Response] | None = None

    async def migrate(*args: str) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable, "-m", "alembic", *args,
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, **integration_urls, "APP_ENV": "local", "PGAPPNAME": "readyz-downgrade-test"},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )

    async def finish_migration(child: asyncio.subprocess.Process) -> None:
        try:
            stdout, stderr = await asyncio.wait_for(child.communicate(), 15)
        finally:
            if child.returncode is None:
                child.kill()
                await child.communicate()
        assert child.returncode == 0, (stdout, stderr)

    async def wait_for_blocked(user: str, mode: str) -> None:
        async with asyncio.timeout(10):
            while True:
                async with admin.connect() as observer:
                    blocked = (await observer.execute(text("""
                        SELECT EXISTS (SELECT 1 FROM pg_locks l
                          JOIN pg_stat_activity a ON a.pid = l.pid
                          WHERE a.usename = :user AND NOT l.granted
                          AND l.relation = 'public.idempotency_records'::regclass
                          AND l.mode = :mode)
                    """), {"user": user, "mode": mode})).scalar_one()
                if blocked:
                    return
                await asyncio.sleep(0.05)

    try:
        async with web_app.router.lifespan_context(web_app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=web_app), base_url="http://test"
        ) as client:
            assert (await client.get("/readyz")).status_code == 200
            async with admin.connect() as blocker:
                await blocker.execute(text("SET ROLE reconcileos_owner"))
                await blocker.execute(text("LOCK TABLE public.idempotency_records IN ACCESS EXCLUSIVE MODE"))
                process = await migrate("downgrade", "0006_erp_writer_protocol")
                await wait_for_blocked("reconcileos_migrator", "AccessExclusiveLock")
                ready_task = asyncio.create_task(client.get("/readyz"))
                await wait_for_blocked("reconcileos_app", "AccessShareLock")
                async with admin.connect() as observer:
                    epoch_locked = (await observer.execute(text("""
                        SELECT EXISTS (SELECT 1 FROM pg_locks l
                          JOIN pg_stat_activity a ON a.pid = l.pid
                          WHERE a.usename = 'reconcileos_app' AND l.granted
                          AND l.relation = 'public.protocol_installation'::regclass)
                    """))).scalar_one()
                assert not epoch_locked
                await blocker.rollback()
            await finish_migration(process)
            assert (await asyncio.wait_for(ready_task, 15)).status_code == 503
            assert (await client.get("/readyz")).status_code == 503
            await finish_migration(await migrate("upgrade", "head"))
            assert (await client.get("/readyz")).status_code == 200
    finally:
        if process is not None and process.returncode is None:
            process.kill()
            await process.communicate()
        if ready_task is not None and not ready_task.done():
            ready_task.cancel()
            await asyncio.gather(ready_task, return_exceptions=True)
        try:
            await finish_migration(await migrate("upgrade", "head"))
        finally:
            await admin.dispose()
            await get_engine().dispose()
            get_engine.cache_clear()
            get_settings.cache_clear()
