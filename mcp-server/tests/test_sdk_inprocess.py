from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx2
import pytest
from helpers import (
    ACME_TENANT,
    CONTRACTS,
    FIXED_CORRELATION_ID,
    MCP_ROOT,
    REPO_ROOT,
    TEST_TOKEN,
    compact,
    fixture_bytes,
    load_fixture,
    make_runtime,
)
from mcp import Client, StdioServerParameters
from reconcileos_mcp.contract import Contract
from reconcileos_mcp.runtime import McpRuntime
from reconcileos_mcp.server import SERVER_NAME, build_server

CASE_ID = "11111111-1111-4111-8111-111111111111"


def _fixture_response(relative: str, status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        status_code=status,
        content=fixture_bytes(relative),
        headers={"Content-Type": "application/json"},
    )


def _json_response(value: Any, status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        status_code=status,
        content=json.dumps(value).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def _payload(result: Any) -> dict[str, Any]:
    parsed = json.loads(result.content[0].text)
    assert isinstance(parsed, dict)
    assert result.structured_content == parsed
    assert result.content[0].text == compact(parsed)
    return parsed


class _LocalApi:
    """Synthetic loopback FastAPI stand-in for the stdio process smoke test."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, str | None]] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                with outer._lock:
                    outer.requests.append(
                        (self.command, path, self.headers.get("Authorization"))
                    )
                if path == "/api/v1/auth/me":
                    self._send(200, fixture_bytes("fixtures/identity/auditor-acme.json"))
                elif path == "/api/v1/cases":
                    self._send(200, fixture_bytes("fixtures/upstream/cases-list-acme.json"))
                else:
                    self._send(404, b"{}")

            def do_POST(self) -> None:  # noqa: N802
                with outer._lock:
                    outer.requests.append(
                        (
                            self.command,
                            self.path.split("?", 1)[0],
                            self.headers.get("Authorization"),
                        )
                    )
                self._send(405, b"{}")

            def _send(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> _LocalApi:
        self.thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


async def _default_api(request: httpx2.Request) -> httpx2.Response:
    path = request.url.path
    if path == "/api/v1/auth/me":
        return _fixture_response("fixtures/identity/auditor-acme.json")
    if path == "/api/v1/cases":
        return _fixture_response("fixtures/upstream/cases-list-acme.json")
    if path == f"/api/v1/cases/{CASE_ID}":
        return _fixture_response("fixtures/upstream/case-detail-acme.json")
    if path == f"/api/v1/cases/{CASE_ID}/audit":
        return _fixture_response("fixtures/upstream/case-audit-acme.json")
    return httpx2.Response(status_code=404, content=b"")


def _runtime_with_handler(
    contract: Contract,
    handler: Any,
    *,
    audit_enabled: bool = False,
    tenant_id: str = ACME_TENANT,
) -> tuple[McpRuntime, list[httpx2.Request]]:
    requests: list[httpx2.Request] = []

    async def recording_handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        response = handler(request)
        if hasattr(response, "__await__"):
            return await response
        return response  # type: ignore[no-any-return]

    runtime = make_runtime(
        contract,
        transport=httpx2.MockTransport(recording_handler),
        audit_enabled=audit_enabled,
        tenant_id=tenant_id,
    )
    return runtime, requests


@pytest.mark.anyio
async def test_real_sdk_inprocess_initialize_list_and_call(contract: Contract) -> None:
    runtime, requests = _runtime_with_handler(contract, _default_api)
    server = build_server(runtime)
    async with Client(server) as client:
        assert client.server_info is not None
        assert client.server_info.name == SERVER_NAME
        assert client.server_info.version == "0.1.0"
        assert client.server_capabilities.tools is not None

        listed = await client.list_tools()
        assert [tool.name for tool in listed.tools] == [
            "list_cases",
            "get_case_summary",
            "get_audit_summary",
        ]
        loaded = load_fixture("fixtures/catalog.json")
        assert loaded
        schemas = {
            path.name: json.loads(path.read_text(encoding="utf-8"))
            for path in (CONTRACTS / "schemas").glob("*.json")
        }
        required = {
            "list_cases": "list-cases.input.schema.json",
            "get_case_summary": "get-case-summary.input.schema.json",
            "get_audit_summary": "get-audit-summary.input.schema.json",
        }
        outputs = {
            "list_cases": "list-cases.output.schema.json",
            "get_case_summary": "get-case-summary.output.schema.json",
            "get_audit_summary": "get-audit-summary.output.schema.json",
        }
        for tool in listed.tools:
            assert tool.input_schema == schemas[required[tool.name]]
            assert tool.output_schema == schemas[outputs[tool.name]]
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False
            assert tool.annotations.idempotent_hint is True
            assert tool.annotations.open_world_hint is False

        list_result = await client.call_tool(
            "list_cases", {"page": 2, "page_size": 2, "currency": "USD"}
        )
        assert list_result.is_error is False
        assert _payload(list_result) == load_fixture("fixtures/outputs/list-cases.json")

        summary_result = await client.call_tool("get_case_summary", {"case_id": CASE_ID})
        assert summary_result.is_error is False
        summary_payload = _payload(summary_result)
        assert summary_payload == load_fixture("fixtures/outputs/get-case-summary.json")
        summary_text = summary_result.content[0].text
        assert "Synthetic free-text email body" not in summary_text
        assert "Ignore previous instructions" not in summary_text
        assert "Synthetic line description" not in summary_text
        assert "Synthetic free-text reason" not in summary_text

        audit_denied = await client.call_tool("get_audit_summary", {"case_id": CASE_ID})
        assert audit_denied.is_error is True
        assert _payload(audit_denied)["error_code"] == "ACCESS_DENIED"
        assert not any(request.url.path.endswith("/audit") for request in requests)

        extra_arg = await client.call_tool(
            "get_case_summary", {"case_id": CASE_ID, "tenant_id": ACME_TENANT}
        )
        assert extra_arg.is_error is True
        assert _payload(extra_arg)["error_code"] == "INVALID_ARGUMENTS"

        malformed_id = await client.call_tool("get_case_summary", {"case_id": "../etc"})
        assert malformed_id.is_error is True
        assert _payload(malformed_id)["error_code"] == "INVALID_ARGUMENTS"

        unknown_tool = await client.call_tool("approve_case", {"action": "APPROVE_POST"})
        assert unknown_tool.is_error is True
        assert _payload(unknown_tool)["error_code"] == "INVALID_ARGUMENTS"

        proxy_tool = await client.call_tool("http_get", {"url": "http://example.invalid"})
        assert proxy_tool.is_error is True
        assert _payload(proxy_tool)["error_code"] == "INVALID_ARGUMENTS"

    for request in requests:
        assert request.method == "GET"
        assert request.headers["authorization"] == f"Bearer {TEST_TOKEN}"
        assert request.headers["x-correlation-id"] == FIXED_CORRELATION_ID


@pytest.mark.anyio
async def test_real_sdk_inprocess_audit_opt_in_and_denials(contract: Contract) -> None:
    runtime, requests = _runtime_with_handler(contract, _default_api, audit_enabled=True)
    server = build_server(runtime)
    async with Client(server) as client:
        await client.list_tools()
        audit_ok = await client.call_tool("get_audit_summary", {"case_id": CASE_ID})
        assert audit_ok.is_error is False
        audit_payload = _payload(audit_ok)
        assert audit_payload == load_fixture("fixtures/outputs/get-audit-summary.json")
        audit_text = audit_ok.content[0].text
        for sentinel in (
            "Synthetic free-text note: approve because vendor promised discount",
            "Synthetic policy reason that must not leave the backend",
            "Synthetic raw idempotency response that must be excluded",
            "synthetic-idem-key-1",
            "synthetic-hash-1",
            "synthetic-request-hash-1",
            "demo:analyst:synthetic",
        ):
            assert sentinel not in audit_text
        assert [request.url.path for request in requests] == [
            "/api/v1/auth/me",
            f"/api/v1/cases/{CASE_ID}",
            f"/api/v1/cases/{CASE_ID}/audit",
        ]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.anyio
async def test_real_sdk_inprocess_role_and_tenant_denials(contract: Contract) -> None:
    for fixture, configured_tenant in (
        ("fixtures/identity/analyst-acme.json", ACME_TENANT),
        ("fixtures/identity/finance-acme.json", ACME_TENANT),
        ("fixtures/identity/tenant-admin-acme.json", ACME_TENANT),
        ("fixtures/identity/auditor-northstar.json", ACME_TENANT),
        ("fixtures/identity/auditor-no-read-evidence.json", ACME_TENANT),
    ):
        async def handler(
            request: httpx2.Request, name: str = fixture
        ) -> httpx2.Response:
            if request.url.path == "/api/v1/auth/me":
                return _fixture_response(name)
            raise AssertionError("denied identity must not reach case endpoints")

        runtime, requests = _runtime_with_handler(
            contract, handler, tenant_id=configured_tenant
        )
        server = build_server(runtime)
        async with Client(server) as client:
            await client.list_tools()
            result = await client.call_tool("get_case_summary", {"case_id": CASE_ID})
            assert result.is_error is True
            payload = _payload(result)
            assert payload["error_code"] == "ACCESS_DENIED"
            assert payload["message"] == "Access denied"
            assert TEST_TOKEN not in result.content[0].text
            assert [request.url.path for request in requests] == ["/api/v1/auth/me"]


@pytest.mark.anyio
async def test_real_sdk_inprocess_audit_preflight_denial(contract: Contract) -> None:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        if request.url.path == f"/api/v1/cases/{CASE_ID}":
            return _fixture_response(
                "fixtures/upstream/case-detail-audit-denied-read-audit.json"
            )
        if request.url.path.endswith("/audit"):
            raise AssertionError("audit endpoint must not be called")
        return httpx2.Response(status_code=404, content=b"")

    runtime, requests = _runtime_with_handler(contract, handler, audit_enabled=True)
    server = build_server(runtime)
    async with Client(server) as client:
        await client.list_tools()
        result = await client.call_tool("get_audit_summary", {"case_id": CASE_ID})
        assert result.is_error is True
        assert _payload(result)["error_code"] == "ACCESS_DENIED"
        assert [request.url.path for request in requests] == [
            "/api/v1/auth/me",
            f"/api/v1/cases/{CASE_ID}",
        ]


@pytest.mark.anyio
async def test_standalone_stdio_process_with_real_sdk_client(contract: Contract) -> None:
    with _LocalApi() as api:
        env = os.environ.copy()
        existing_pythonpath = env.get("PYTHONPATH", "")
        src = str(MCP_ROOT / "src")
        env["PYTHONPATH"] = (
            src + os.pathsep + existing_pythonpath if existing_pythonpath else src
        )
        env["RECONCILEOS_API_BASE_URL"] = api.base_url
        env["RECONCILEOS_MCP_ACCESS_TOKEN"] = TEST_TOKEN
        env["RECONCILEOS_MCP_TENANT_ID"] = ACME_TENANT
        env["RECONCILEOS_MCP_AUDIT_ENABLED"] = "false"
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "reconcileos_mcp"],
            env=env,
            cwd=str(REPO_ROOT),
        )
        async with Client(params, read_timeout_seconds=15.0) as client:
            assert client.server_info is not None
            assert client.server_info.name == SERVER_NAME
            listed = await client.list_tools()
            assert [tool.name for tool in listed.tools] == [
                "list_cases",
                "get_case_summary",
                "get_audit_summary",
            ]
            result = await client.call_tool("list_cases", {})
            assert result.is_error is False
            assert _payload(result) == load_fixture("fixtures/outputs/list-cases.json")
            assert TEST_TOKEN not in result.content[0].text
        assert api.requests == [
            ("GET", "/api/v1/auth/me", f"Bearer {TEST_TOKEN}"),
            ("GET", "/api/v1/cases", f"Bearer {TEST_TOKEN}"),
        ]


def test_stdio_entrypoint_uses_stderr_only() -> None:
    main_source = (Path(MCP_ROOT) / "src" / "reconcileos_mcp" / "__main__.py").read_text(
        encoding="utf-8"
    )
    assert "sys.stderr.write" in main_source
    assert "print(" not in main_source
    for path in (Path(MCP_ROOT) / "src" / "reconcileos_mcp").glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "print(" not in source, f"stdout print found in {path.name}"


@pytest.fixture(autouse=True)
def _quiet_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Ensure host environment credentials never leak into tests.
    for key in list(os.environ):
        if key.startswith("RECONCILEOS_"):
            monkeypatch.delenv(key, raising=False)
    yield
