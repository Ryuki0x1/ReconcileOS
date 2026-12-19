"""Get-only, bounded, no-redirect HTTP adapter for the configured local FastAPI."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import cast

import anyio
import httpx2

from .config import McpConfig, normalize_local_base_url, token_is_usable

ALLOWED_PATHS = (
    re.compile(r"/api/v1/auth/me"),
    re.compile(r"/api/v1/cases"),
    re.compile(r"/api/v1/cases/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"),
    re.compile(
        r"/api/v1/cases/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/audit"
    ),
)
ALLOWED_QUERY_KEYS = frozenset({"status", "currency", "page", "page_size"})
ALLOWED_STATUSES = frozenset(
    {
        "HITL_PAUSED",
        "AUTO_APPROVED",
        "APPROVED_POSTED",
        "POLICY_BLOCKED",
        "ESCALATED",
        "RESOLVED_SHORT_PAY",
        "RESOLVED_CREDIT_MEMO",
    }
)
MAX_QUERY_STATUSES = 7


class UpstreamTimeoutError(Exception):
    """Request or identity deadline exceeded."""


class UpstreamTransportError(Exception):
    """Connection, TLS, protocol or unexpected transport failure."""


class ResponseLimitError(Exception):
    """Response body exceeded the configured byte read cap."""


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    body: bytes


def _validate_path(path: str) -> None:
    if not any(pattern.fullmatch(path) for pattern in ALLOWED_PATHS):
        raise ValueError("unsupported upstream path")


def _validate_params(params: tuple[tuple[str, str], ...]) -> None:
    status_count = 0
    for key, value in params:
        if key not in ALLOWED_QUERY_KEYS:
            raise ValueError("unsupported upstream query parameter")
        if not isinstance(value, str):
            raise ValueError("invalid upstream query parameter")
        if key == "status":
            status_count += 1
        if key == "currency":
            if not re.fullmatch(r"[A-Z]{3}", value):
                raise ValueError("invalid currency")
        if key == "page":
            if not re.fullmatch(r"[1-9][0-9]{0,2}", value) or not 1 <= int(value) <= 200:
                raise ValueError("invalid page")
        if key == "page_size":
            if not re.fullmatch(r"[1-9][0-9]?", value) or not 1 <= int(value) <= 20:
                raise ValueError("invalid page_size")
        if key == "status" and value not in ALLOWED_STATUSES:
            raise ValueError("invalid status")
    if status_count > MAX_QUERY_STATUSES:
        raise ValueError("too many status filters")


class GetOnlyClient:
    """Performs fixed-path GET requests with bounded reads and no redirects."""

    def __init__(
        self,
        config: McpConfig,
        *,
        max_response_bytes: int,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = normalize_local_base_url(config.api_base_url)
        self._token = config.access_token
        self._max_response_bytes = max_response_bytes
        self._transport = transport

    async def get(
        self,
        path: str,
        *,
        params: tuple[tuple[str, str], ...] = (),
        timeout_seconds: float,
        correlation_id: str,
    ) -> HttpResponse:
        _validate_path(path)
        _validate_params(params)
        token = self._token
        if not token_is_usable(token):
            raise UpstreamTransportError("credential unavailable")
        assert token is not None
        url = f"{self._base_url}{path}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "X-Correlation-ID": correlation_id,
            "User-Agent": "reconcileos-mcp/0.1.0",
        }
        query = (
            cast(list[tuple[str, str | int | float | bool | None]], list(params))
            if params
            else None
        )
        timeout = httpx2.Timeout(
            connect=timeout_seconds,
            read=timeout_seconds,
            write=timeout_seconds,
            pool=timeout_seconds,
        )

        async def _perform() -> HttpResponse:
            try:
                # A fresh client per request avoids shared cookies, sessions or caches.
                async with httpx2.AsyncClient(
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                    timeout=timeout,
                ) as client:
                    async with client.stream(
                        "GET",
                        url,
                        params=query,
                        headers=headers,
                        follow_redirects=False,
                    ) as response:
                        status = response.status_code
                        if status != 200:
                            return HttpResponse(status=status, body=b"")
                        declared_length = response.headers.get("content-length")
                        if declared_length is not None:
                            try:
                                if int(declared_length) > self._max_response_bytes:
                                    raise ResponseLimitError
                            except ValueError:
                                pass
                        buffer = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(buffer) + len(chunk) > self._max_response_bytes:
                                raise ResponseLimitError
                            buffer.extend(chunk)
                        return HttpResponse(status=status, body=bytes(buffer))
            except (ResponseLimitError, UpstreamTimeoutError, UpstreamTransportError):
                raise
            except httpx2.TimeoutException as exc:
                raise UpstreamTimeoutError from exc
            except (httpx2.HTTPError, OSError) as exc:
                raise UpstreamTransportError from exc

        with anyio.move_on_after(timeout_seconds) as scope:
            response = await _perform()
        if scope.cancelled_caught:
            raise UpstreamTimeoutError
        return response
