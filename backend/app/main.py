from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.api import auth, cases, evals, policy, simulator, webhooks
from app.api.errors import (
    CorrelationMiddleware,
    UnhandledErrorMiddleware,
    register_exception_handlers,
)
from app.config import get_settings
from app.db.checkpoint import checkpoint_saver, verify_checkpoint_storage_ready
from app.db.engine import (
    get_engine,
    verify_app_role_privileges,
    verify_app_storage_ready,
)
from app.integrations.embeddings import (
    close_shared_embedding_provider,
    get_embedding_provider,
)
from app.integrations.llm_provider import (
    close_cached_llm_provider,
    get_llm_provider,
)
from app.integrations.tracing import configure_langsmith_env


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_langsmith_env()
    engine = get_engine()
    try:
        await verify_app_role_privileges(engine)
        get_embedding_provider()
        get_llm_provider()
        yield
    finally:
        try:
            await close_shared_embedding_provider()
        finally:
            try:
                await close_cached_llm_provider()
            finally:
                await engine.dispose()


class DemoGateMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        path = request.url.path
        disabled = path in {
            "/api/v1/auth/demo-directory",
            "/api/v1/auth/demo-token",
            "/api/v1/simulator/run",
        } or (path == "/api/v1/evals/run" and request.method == "POST")
        if disabled and not get_settings().demo_mode:
            return JSONResponse(
                status_code=404,
                content={
                    "error_code": "HTTP_404",
                    "message": "Not found",
                    "detail": None,
                    "correlation_id": getattr(request.state, "correlation_id", ""),
                },
            )
        return await call_next(request)


app = FastAPI(lifespan=lifespan)
app.add_middleware(DemoGateMiddleware)
app.add_middleware(UnhandledErrorMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Correlation-ID"],
)
app.add_middleware(CorrelationMiddleware)
register_exception_handlers(app)
app.include_router(auth.router, prefix="/api/v1")
app.include_router(policy.router, prefix="/api/v1")
app.include_router(webhooks.router, prefix="/api/v1")
app.include_router(cases.router, prefix="/api/v1")
app.include_router(simulator.router, prefix="/api/v1")
app.include_router(evals.router)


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
