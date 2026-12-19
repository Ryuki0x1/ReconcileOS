"""Fail-closed tool runtime for the optional ReconcileOS read-only MCP server."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from typing import Any

import anyio
import httpx2

from .config import McpConfig, tenant_id_is_valid, token_is_usable
from .contract import Contract, Deadlines
from .errors import ToolFailure
from .http_adapter import (
    GetOnlyClient,
    HttpResponse,
    ResponseLimitError,
    UpstreamTimeoutError,
    UpstreamTransportError,
)
from .projections import (
    parse_json_body,
    project_audit_summary,
    project_case_summary,
    project_list_cases,
)

logger = logging.getLogger("reconcileos_mcp")

_CORRELATION_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,128}")


def _safe_tool_name(name: object) -> str:
    if name in {"list_cases", "get_case_summary", "get_audit_summary"}:
        return str(name)
    return "unknown"


class McpRuntime:
    """One-process runtime; no state or cache is shared across tool calls."""

    def __init__(
        self,
        config: McpConfig,
        contract: Contract,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        deadlines: Deadlines | None = None,
        correlation_id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._config = config
        self.contract = contract
        self._transport = transport
        self._deadlines = deadlines if deadlines is not None else contract.deadlines
        self._correlation_id_factory: Callable[[], str] = correlation_id_factory or (
            lambda: str(uuid.uuid4())
        )

    def _new_correlation_id(self) -> str:
        candidate = self._correlation_id_factory()
        if isinstance(candidate, str) and _CORRELATION_ID_PATTERN.fullmatch(candidate):
            return candidate
        return str(uuid.uuid4())

    def _client(self) -> GetOnlyClient:
        return GetOnlyClient(
            self._config,
            max_response_bytes=self.contract.upstream_response_bytes_max,
            transport=self._transport,
        )

    def _error_payload(self, code: str, correlation_id: str, tool_name: object) -> dict[str, Any]:
        logger.warning(
            "mcp_tool_error correlation_id=%s tool=%s error_code=%s",
            correlation_id,
            _safe_tool_name(tool_name),
            code,
        )
        payload = self.contract.error_payload(code, correlation_id)
        if not self.contract.validate(self.contract.error_schema_name, payload):
            raise RuntimeError("contract error schema mismatch")
        return payload

    async def call_tool(self, name: str, arguments: object) -> dict[str, Any]:
        correlation_id = self._new_correlation_id()
        with anyio.move_on_after(self._deadlines.tool_seconds) as tool_scope:
            try:
                await anyio.lowlevel.checkpoint()
                return await self._call_tool_inner(name, arguments, correlation_id)
            except ToolFailure as failure:
                return self._error_payload(failure.code, correlation_id, name)
            except anyio.get_cancelled_exc_class():
                if tool_scope.cancel_called:
                    return self._error_payload("UPSTREAM_TIMEOUT", correlation_id, name)
                return self._error_payload("CANCELLED", correlation_id, name)
            except Exception as exc:
                logger.warning(
                    "mcp_internal_error correlation_id=%s tool=%s error_type=%s",
                    correlation_id,
                    _safe_tool_name(name),
                    type(exc).__name__,
                )
                return self._error_payload("UPSTREAM_UNAVAILABLE", correlation_id, name)
        if tool_scope.cancelled_caught:
            return self._error_payload("UPSTREAM_TIMEOUT", correlation_id, name)
        return self._error_payload("UPSTREAM_UNAVAILABLE", correlation_id, name)  # pragma: no cover

    async def _call_tool_inner(
        self, name: str, arguments: object, correlation_id: str
    ) -> dict[str, Any]:
        if not token_is_usable(self._config.access_token):
            raise ToolFailure("ACCESS_DENIED")
        if not tenant_id_is_valid(self._config.tenant_id):
            raise ToolFailure("ACCESS_DENIED")
        token = self._config.access_token
        assert token is not None and token_is_usable(token)

        identity = await self._fetch_identity(token, correlation_id)

        if name not in self.contract.tools:
            raise ToolFailure("INVALID_ARGUMENTS")
        tool = self.contract.tools[name]
        capabilities = identity["capabilities"]
        for capability in tool.required_capabilities:
            if capabilities.get(capability) is not True:
                raise ToolFailure("ACCESS_DENIED")
        if tool.requires_audit_opt_in and not self._config.audit_enabled:
            raise ToolFailure("ACCESS_DENIED")

        if not isinstance(arguments, dict):
            raise ToolFailure("INVALID_ARGUMENTS")
        if not self.contract.validate(tool.input_schema_name, arguments):
            raise ToolFailure("INVALID_ARGUMENTS")

        if name == "list_cases":
            return await self._list_cases(arguments, token, correlation_id)
        if name == "get_case_summary":
            return await self._get_case_summary(arguments, token, correlation_id)
        if name == "get_audit_summary":
            return await self._get_audit_summary(arguments, token, correlation_id)
        raise ToolFailure("INVALID_ARGUMENTS")  # pragma: no cover

    async def _fetch_identity(self, token: str, correlation_id: str) -> dict[str, Any]:
        client = self._client()
        try:
            response = await client.get(
                "/api/v1/auth/me",
                timeout_seconds=self._deadlines.identity_seconds,
                correlation_id=correlation_id,
            )
        except ResponseLimitError as exc:
            raise ToolFailure("OUTPUT_LIMIT_EXCEEDED") from exc
        except UpstreamTimeoutError as exc:
            raise ToolFailure("UPSTREAM_TIMEOUT") from exc
        except UpstreamTransportError as exc:
            raise ToolFailure("UPSTREAM_UNAVAILABLE") from exc

        status = response.status
        if status == 401:
            raise ToolFailure("ACCESS_EXPIRED")
        if status == 429 or status >= 500:
            raise ToolFailure("UPSTREAM_UNAVAILABLE")
        if status != 200:
            raise ToolFailure("ACCESS_DENIED")

        try:
            identity = parse_json_body(response.body)
        except ToolFailure as exc:
            raise ToolFailure("ACCESS_DENIED") from exc
        if not isinstance(identity, dict):
            raise ToolFailure("ACCESS_DENIED")
        if not self.contract.validate(self.contract.identity_schema_name, identity):
            raise ToolFailure("ACCESS_DENIED")
        if identity["actor"]["role"] != self.contract.required_role:
            raise ToolFailure("ACCESS_DENIED")
        if identity["tenant"]["id"] != self._config.tenant_id:
            raise ToolFailure("ACCESS_DENIED")
        return identity

    async def _get(
        self,
        path: str,
        *,
        params: tuple[tuple[str, str], ...],
        token: str,
        correlation_id: str,
    ) -> HttpResponse:
        client = self._client()
        try:
            return await client.get(
                path,
                params=params,
                timeout_seconds=self._deadlines.upstream_seconds,
                correlation_id=correlation_id,
            )
        except ResponseLimitError as exc:
            raise ToolFailure("OUTPUT_LIMIT_EXCEEDED") from exc
        except UpstreamTimeoutError as exc:
            raise ToolFailure("UPSTREAM_TIMEOUT") from exc
        except UpstreamTransportError as exc:
            raise ToolFailure("UPSTREAM_UNAVAILABLE") from exc

    @staticmethod
    def _raise_for_upstream_status(response: HttpResponse) -> None:
        status = response.status
        if status == 200:
            return
        if status == 401:
            raise ToolFailure("ACCESS_EXPIRED")
        if status == 403:
            raise ToolFailure("ACCESS_DENIED")
        if status == 404:
            raise ToolFailure("CASE_NOT_FOUND")
        if status == 429 or status >= 500:
            raise ToolFailure("UPSTREAM_UNAVAILABLE")
        raise ToolFailure("UPSTREAM_UNAVAILABLE")

    async def _list_cases(
        self,
        arguments: dict[str, Any],
        token: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        statuses = arguments.get("status")
        if isinstance(statuses, list):
            for status in statuses:
                params.append(("status", str(status)))
        if "currency" in arguments:
            params.append(("currency", str(arguments["currency"])))
        if "page" in arguments:
            params.append(("page", str(arguments["page"])))
        if "page_size" in arguments:
            params.append(("page_size", str(arguments["page_size"])))
        response = await self._get(
            "/api/v1/cases",
            params=tuple(params),
            token=token,
            correlation_id=correlation_id,
        )
        self._raise_for_upstream_status(response)
        upstream = parse_json_body(response.body)
        return project_list_cases(self.contract, arguments, upstream)

    async def _get_case_summary(
        self,
        arguments: dict[str, Any],
        token: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        case_id = arguments["case_id"]
        response = await self._get(
            f"/api/v1/cases/{case_id}",
            params=(),
            token=token,
            correlation_id=correlation_id,
        )
        self._raise_for_upstream_status(response)
        upstream = parse_json_body(response.body)
        return project_case_summary(self.contract, upstream)

    async def _get_audit_summary(
        self,
        arguments: dict[str, Any],
        token: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        case_id = arguments["case_id"]
        case_path = f"/api/v1/cases/{case_id}"
        detail_response = await self._get(
            case_path,
            params=(),
            token=token,
            correlation_id=correlation_id,
        )
        self._raise_for_upstream_status(detail_response)
        detail = parse_json_body(detail_response.body)
        if not isinstance(detail, dict):
            raise ToolFailure("INVALID_UPSTREAM_RESPONSE")
        if detail.get("tenant_id") != self._config.tenant_id:
            raise ToolFailure("ACCESS_DENIED")
        summary = detail.get("case_summary")
        if not isinstance(summary, dict) or summary.get("id") != case_id:
            raise ToolFailure("ACCESS_DENIED")
        allowed_actions = detail.get("allowed_actions")
        if not isinstance(allowed_actions, dict):
            raise ToolFailure("ACCESS_DENIED")
        if allowed_actions.get("read_audit") is not True:
            raise ToolFailure("ACCESS_DENIED")

        audit_response = await self._get(
            f"{case_path}/audit",
            params=(),
            token=token,
            correlation_id=correlation_id,
        )
        self._raise_for_upstream_status(audit_response)
        upstream = parse_json_body(audit_response.body)
        return project_audit_summary(self.contract, upstream)
