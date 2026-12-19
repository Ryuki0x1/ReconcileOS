from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
import httpx2
from reconcileos_mcp.config import McpConfig
from reconcileos_mcp.contract import Contract, Deadlines
from reconcileos_mcp.projections import compact_json
from reconcileos_mcp.runtime import McpRuntime

REPO_ROOT = Path(__file__).resolve().parents[2]
MCP_ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = MCP_ROOT / "contracts"
FIXED_CORRELATION_ID = "synth-cid-0001"
TEST_TOKEN = "synthetic-test-auditor-token-not-real"
ACME_TENANT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
NORTHSTAR_TENANT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
GLOBEX_TENANT = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
BASE_URL = "http://127.0.0.1:8000"


def fixture_path(relative: str) -> Path:
    path = (CONTRACTS / relative).resolve()
    if not path.is_relative_to(CONTRACTS) or not path.is_file():
        raise AssertionError(f"missing or invalid fixture path: {relative}")
    return path


def load_fixture(relative: str) -> Any:
    return json.loads(fixture_path(relative).read_text(encoding="utf-8"))


def fixture_bytes(relative: str) -> bytes:
    return fixture_path(relative).read_bytes()


def load_scenarios() -> list[dict[str, Any]]:
    scenarios = load_fixture("fixtures/scenarios.json")
    assert isinstance(scenarios, list)
    return scenarios


def make_config(
    *,
    tenant_id: str = ACME_TENANT,
    audit_enabled: bool = False,
    access_token: str | None = TEST_TOKEN,
    api_base_url: str = BASE_URL,
) -> McpConfig:
    return McpConfig(
        api_base_url=api_base_url,
        access_token=access_token,
        tenant_id=tenant_id,
        audit_enabled=audit_enabled,
    )


def make_runtime(
    contract: Contract,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    correlation_id: str = FIXED_CORRELATION_ID,
    deadlines: Deadlines | None = None,
    **config_kwargs: Any,
) -> McpRuntime:
    return McpRuntime(
        make_config(**config_kwargs),
        contract,
        transport=transport,
        deadlines=deadlines,
        correlation_id_factory=lambda: correlation_id,
    )


@dataclass
class RecordedRequest:
    method: str
    path: str
    query: tuple[tuple[str, str], ...]
    headers: dict[str, str]


@dataclass
class ScenarioResult:
    payload: dict[str, Any]
    requests: list[RecordedRequest]
    token_used: str | None
    config: McpConfig


class ScenarioMock:
    def __init__(self, scenario: dict[str, Any]) -> None:
        self.scenario = scenario
        self.requests: list[RecordedRequest] = []

    def _identity_spec(self) -> dict[str, Any]:
        state = self.scenario.get("credential_state")
        if state == "expired":
            return {"http_status": 401, "body_fixture": None}
        if state in {"missing", "malformed"}:
            return {"http_status": 500, "body_fixture": None}
        spec = self.scenario.get("identity")
        if not isinstance(spec, dict):
            return {"http_status": 500, "body_fixture": None}
        return spec

    def _upstream_spec(self, path: str) -> dict[str, Any]:
        upstream = self.scenario.get("upstream")
        if not isinstance(upstream, dict):
            return {"http_status": 500, "body_fixture": None}
        tool = self.scenario.get("tool")
        if tool == "get_audit_summary" and not path.endswith("/audit"):
            case_detail = upstream.get("case_detail")
            if isinstance(case_detail, dict):
                return case_detail
            # Missing preflight authorization data fails closed after the GET.
            return {"http_status": 200, "body_payload": {}}
        return upstream

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        query = tuple((key, value) for key, value in request.url.params.multi_items())
        self.requests.append(
            RecordedRequest(
                method=request.method,
                path=request.url.path,
                query=query,
                headers={key.lower(): value for key, value in request.headers.items()},
            )
        )
        if request.method != "GET":
            return httpx2.Response(status_code=405, content=b"")
        path = request.url.path
        if path == "/api/v1/auth/me":
            return self._serve_spec(self._identity_spec())
        if path == "/api/v1/cases":
            if self.scenario.get("tool") != "list_cases":
                return httpx2.Response(status_code=500, content=b"")
            return self._serve_spec(self._upstream_spec(path))
        if path.startswith("/api/v1/cases/"):
            if path.endswith("/audit"):
                if self.scenario.get("tool") != "get_audit_summary":
                    return httpx2.Response(status_code=500, content=b"")
                return self._serve_spec(self._upstream_spec(path))
            if self.scenario.get("tool") not in {"get_case_summary", "get_audit_summary"}:
                return httpx2.Response(status_code=500, content=b"")
            return self._serve_spec(self._upstream_spec(path))
        return httpx2.Response(status_code=500, content=b"")

    def _serve_spec(self, spec: dict[str, Any]) -> httpx2.Response:
        if spec.get("timed_out") is True:
            raise httpx2.ReadTimeout("synthetic timeout")
        if spec.get("transport_error") is True:
            raise httpx2.ConnectError("synthetic transport failure")
        status = spec.get("http_status")
        if not isinstance(status, int) or isinstance(status, bool):
            status = 500
        content = b""
        if status == 200:
            if "body_payload" in spec:
                content = json.dumps(spec["body_payload"]).encode("utf-8")
            else:
                body_ref = spec.get("body_fixture")
                if not isinstance(body_ref, str):
                    return httpx2.Response(status_code=500, content=b"")
                content = fixture_bytes(body_ref)
                response_bytes = spec.get("response_bytes")
                if response_bytes is not None:
                    if not isinstance(response_bytes, int) or response_bytes < len(content):
                        raise AssertionError("invalid synthetic response_bytes")
                    if response_bytes > len(content):
                        content = content + b" " * (response_bytes - len(content))
        headers = {"Content-Type": "application/json"} if content else {}
        return httpx2.Response(status_code=status, content=content, headers=headers)

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)


def config_for_scenario(scenario: dict[str, Any]) -> McpConfig:
    state = scenario.get("credential_state")
    if state == "missing":
        token: str | None = None
    elif state == "malformed":
        token = "malformed token with spaces"
    else:
        token = TEST_TOKEN
    return make_config(
        tenant_id=scenario["configured_tenant_id"],
        audit_enabled=scenario.get("audit_enabled") is True,
        access_token=token,
    )


async def run_scenario(scenario: dict[str, Any], contract: Contract) -> ScenarioResult:
    config = config_for_scenario(scenario)
    mock = ScenarioMock(scenario)
    runtime = McpRuntime(
        config,
        contract,
        transport=mock.transport(),
        correlation_id_factory=lambda: FIXED_CORRELATION_ID,
    )
    arguments = load_fixture(scenario["arguments_fixture"])
    if scenario.get("cancelled") is True:
        with anyio.CancelScope() as scope:
            scope.cancel()
            payload = await runtime.call_tool(scenario["tool"], arguments)
    else:
        payload = await runtime.call_tool(scenario["tool"], arguments)
    return ScenarioResult(
        payload=payload,
        requests=mock.requests,
        token_used=config.access_token,
        config=config,
    )


def contains_key(value: Any, key: str) -> bool:
    if isinstance(value, dict):
        if key in value:
            return True
        return any(contains_key(child, key) for child in value.values())
    if isinstance(value, list):
        return any(contains_key(child, key) for child in value)
    return False


def contains_string(value: Any, needle: str) -> bool:
    if isinstance(value, str):
        return needle in value
    if isinstance(value, dict):
        return any(contains_string(child, needle) for child in value.values())
    if isinstance(value, list):
        return any(contains_string(child, needle) for child in value)
    return False


def compact(payload: Any) -> str:
    return compact_json(payload)
