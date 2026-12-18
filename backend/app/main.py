from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from psycopg import AsyncConnection

from app.db.checkpoint import checkpoint_saver, verify_checkpoint_storage_ready
from app.db.engine import (
    get_engine,
    verify_app_role_privileges,
    verify_app_storage_ready,
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine = get_engine()
    try:
        await verify_app_role_privileges(engine)
        yield
    finally:
        await engine.dispose()


app = FastAPI(lifespan=lifespan)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "reconcileos_api"}


@app.get("/readyz")
async def readyz() -> dict[str, str]:
    try:
        engine = get_engine()
        await verify_app_role_privileges(engine)
        await verify_app_storage_ready(engine)
        async with checkpoint_saver(ddl=False) as saver:
            if not isinstance(saver.conn, AsyncConnection):
                raise TypeError("Checkpoint connection is unavailable")
            await verify_checkpoint_storage_ready(saver.conn)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Service not ready") from exc
    return {"status": "ready"}
