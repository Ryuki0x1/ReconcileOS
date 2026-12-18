"""Consistent HTTP errors and request correlation."""

import logging
import re
from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

_CORRELATION_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_correlation_id: ContextVar[str] = ContextVar("correlation_id", default="")


def get_correlation_id() -> str:
    return _correlation_id.get()


class DomainError(Exception):
    def __init__(
        self, status_code: int, error_code: str, message: str, detail: Any = None
    ) -> None:
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.detail = detail
        super().__init__(message)


class ERPMatchPrecisionError(DomainError):
    """Precision failure while matching usable ERP evidence against an invoice."""

    def __init__(self) -> None:
        super().__init__(422, "FINANCIAL_PRECISION_EXCEEDED", "Calculated financial value exceeds supported precision")


class CorrelationMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        supplied = Headers(scope=scope).get("X-Correlation-ID", "")
        correlation_id = (
            supplied if _CORRELATION_ID.fullmatch(supplied) else str(uuid4())
        )
        scope.setdefault("state", {})["correlation_id"] = correlation_id
        token = _correlation_id.set(correlation_id)

        async def send_with_correlation(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Correlation-ID"] = correlation_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_correlation)
        finally:
            _correlation_id.reset(token)


class UnhandledErrorMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        response_started = False

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception as exc:
            if not response_started:
                cid = get_correlation_id() or str(
                    scope.get("state", {}).get("correlation_id", "")
                )
                logger.warning(
                    "Unhandled HTTP exception correlation_id=%s error_type=%s",
                    cid,
                    type(exc).__name__,
                )
                error_response = JSONResponse(
                    status_code=500,
                    content={
                        "error_code": "HTTP_500",
                        "message": "Internal server error",
                        "detail": None,
                        "correlation_id": cid,
                    },
                )
                await error_response(scope, receive, tracked_send)
            raise


def register_exception_handlers(app: FastAPI) -> None:
    def response(
        request: Request,
        status: int,
        code: str,
        message: str,
        detail: Any,
        headers: Mapping[str, str] | None = None,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status,
            content={
                "error_code": code,
                "message": message,
                "detail": detail,
                "correlation_id": getattr(request.state, "correlation_id", ""),
            },
            headers=headers,
        )

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        return response(
            request, exc.status_code, exc.error_code, exc.message, exc.detail
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        message = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return response(
            request,
            exc.status_code,
            f"HTTP_{exc.status_code}",
            message,
            None if isinstance(exc.detail, str) else exc.detail,
            exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = [
            {"loc": list(item["loc"]), "msg": item["msg"], "type": item["type"]}
            for item in exc.errors()
        ]
        return response(
            request, 422, "VALIDATION_ERROR", "Request validation failed", details
        )
