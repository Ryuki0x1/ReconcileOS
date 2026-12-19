from __future__ import annotations

import json
import logging
import time
from typing import Any

import anyio
import httpx2
import pytest
from helpers import (
    FIXED_CORRELATION_ID,
    TEST_TOKEN,
    compact,
    fixture_bytes,
    load_fixture,
    make_config,
    make_runtime,
)
from reconcileos_mcp.contract import Contract, Deadlines
from reconcileos_mcp.http_adapter import GetOnlyClient
from reconcileos_mcp.projections import compact_bytes

CASE_ID = "11111111-1111-4111-8111-111111111111"


def _json_response(value: Any, status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        status_code=status,
        content=json.dumps(value).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def _fixture_response(relative: str, status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        status_code=status,
        content=fixture_bytes(relative),
        headers={"Content-Type": "application/json"},
    )


@pytest.mark.anyio
async def test_list_cases_sends_allowlisted_get_query_only(contract: Contract) -> None:
    requests: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        if request.url.path == "/api/v1/cases":
            return _fixture_response("fixtures/upstream/cases-list-acme.json")
        return httpx2.Response(status_code=500, content=b"")

    runtime = make_runtime(contract, transport=httpx2.MockTransport(handler))
    payload = await runtime.call_tool(
        "list_cases",
        {
            "status": ["HITL_PAUSED", "RESOLVED_SHORT_PAY"],
            "currency": "USD",
            "page": 2,
            "page_size": 2,
        },
    )
    assert payload == load_fixture("fixtures/outputs/list-cases.json")
    assert [request.method for request in requests] == ["GET", "GET"]
    assert [request.url.path for request in requests] == ["/api/v1/auth/me", "/api/v1/cases"]
    assert requests[1].url.params.multi_items() == [
        ("status", "HITL_PAUSED"),
        ("status", "RESOLVED_SHORT_PAY"),
        ("currency", "USD"),
        ("page", "2"),
        ("page_size", "2"),
    ]
    assert not any(
        key in {"min_variance", "max_variance", "sla_filter", "injection_only", "sort"}
        for key, _ in requests[1].url.params.multi_items()
    )
    for request in requests:
        assert request.headers["authorization"] == f"Bearer {TEST_TOKEN}"
        assert request.headers["x-correlation-id"] == FIXED_CORRELATION_ID
    assert isinstance(payload["items"][0]["invoice_total"], str)

    requests.clear()
    defaults = make_runtime(contract, transport=httpx2.MockTransport(handler))
    empty_payload = await defaults.call_tool("list_cases", {})
    assert empty_payload == load_fixture("fixtures/outputs/list-cases.json")
    assert requests[1].url.params.multi_items() == []


@pytest.mark.anyio
async def test_redirects_are_never_followed(contract: Contract) -> None:
    requests: list[tuple[str, str]] = []

    def make_handler(redirect_path: str) -> Any:
        async def handler(request: httpx2.Request) -> httpx2.Response:
            requests.append((request.method, request.url.path))
            if request.url.path == redirect_path:
                return httpx2.Response(
                    status_code=302,
                    headers={"Location": "http://127.0.0.1:8000/steal"},
                    content=b"",
                )
            if request.url.path == "/api/v1/auth/me":
                return _fixture_response("fixtures/identity/auditor-acme.json")
            return _fixture_response("fixtures/upstream/cases-list-acme.json")

        return handler

    runtime = make_runtime(
        contract, transport=httpx2.MockTransport(make_handler("/api/v1/auth/me"))
    )
    payload = await runtime.call_tool("list_cases", {})
    assert payload["error_code"] == "ACCESS_DENIED"
    assert requests == [("GET", "/api/v1/auth/me")]

    requests.clear()
    runtime = make_runtime(contract, transport=httpx2.MockTransport(make_handler("/api/v1/cases")))
    payload = await runtime.call_tool("list_cases", {})
    assert payload["error_code"] == "UPSTREAM_UNAVAILABLE"
    assert requests == [("GET", "/api/v1/auth/me"), ("GET", "/api/v1/cases")]

    requests.clear()

    async def audit_handler(request: httpx2.Request) -> httpx2.Response:
        requests.append((request.method, request.url.path))
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        if request.url.path.endswith("/audit"):
            return _fixture_response("fixtures/upstream/case-audit-acme.json")
        return httpx2.Response(
            status_code=302,
            headers={"Location": "http://127.0.0.1:8000/steal"},
            content=b"",
        )

    runtime = make_runtime(
        contract,
        transport=httpx2.MockTransport(audit_handler),
        audit_enabled=True,
    )
    payload = await runtime.call_tool("get_audit_summary", {"case_id": CASE_ID})
    assert payload["error_code"] == "UPSTREAM_UNAVAILABLE"
    assert requests == [
        ("GET", "/api/v1/auth/me"),
        ("GET", f"/api/v1/cases/{CASE_ID}"),
    ]


@pytest.mark.anyio
async def test_token_is_never_logged_or_returned(
    contract: Contract, caplog: pytest.LogCaptureFixture
) -> None:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/analyst-acme.json")
        raise AssertionError("non-auditor must not reach case endpoints")

    caplog.set_level(logging.WARNING, logger="reconcileos_mcp")
    caplog.clear()
    runtime = make_runtime(contract, transport=httpx2.MockTransport(handler))
    payload = await runtime.call_tool("list_cases", {})
    assert payload["error_code"] == "ACCESS_DENIED"
    assert TEST_TOKEN not in compact(payload)
    messages = [
        record.getMessage() for record in caplog.records if record.name == "reconcileos_mcp"
    ]
    assert messages == [
        "mcp_tool_error correlation_id=synth-cid-0001 tool=list_cases error_code=ACCESS_DENIED"
    ]
    assert TEST_TOKEN not in caplog.text

    caplog.clear()
    calls: list[str] = []

    async def identity_ok(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        return httpx2.Response(status_code=500, content=b"")

    runtime = make_runtime(contract, transport=httpx2.MockTransport(identity_ok))
    payload = await runtime.call_tool("approve_case\nleak-token", {"approval": "yes"})
    assert payload["error_code"] == "INVALID_ARGUMENTS"
    messages = [
        record.getMessage() for record in caplog.records if record.name == "reconcileos_mcp"
    ]
    assert messages == [
        "mcp_tool_error correlation_id=synth-cid-0001 tool=unknown error_code=INVALID_ARGUMENTS"
    ]
    assert TEST_TOKEN not in caplog.text
    assert "leak-token" not in caplog.text
    assert TEST_TOKEN not in compact(payload)
    assert calls == ["/api/v1/auth/me"]


@pytest.mark.anyio
async def test_identity_deadline_cancels_inflight_request(contract: Contract) -> None:
    requests: list[str] = []
    cancelled: list[bool] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.url.path)
        try:
            await anyio.sleep(5)
        except BaseException:
            cancelled.append(True)
            raise
        return httpx2.Response(status_code=200, content=b"{}")

    deadlines = Deadlines(identity_seconds=0.05, upstream_seconds=0.05, tool_seconds=0.2)
    runtime = make_runtime(
        contract,
        transport=httpx2.MockTransport(handler),
        deadlines=deadlines,
    )
    started = time.monotonic()
    payload = await runtime.call_tool("list_cases", {})
    elapsed = time.monotonic() - started
    assert payload["error_code"] == "UPSTREAM_TIMEOUT"
    assert requests == ["/api/v1/auth/me"]
    assert cancelled == [True]
    assert elapsed < 1.0


@pytest.mark.anyio
async def test_upstream_deadline_cancels_inflight_request(contract: Contract) -> None:
    requests: list[str] = []
    cancelled: list[bool] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.url.path)
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        try:
            await anyio.sleep(5)
        except BaseException:
            cancelled.append(True)
            raise
        return httpx2.Response(status_code=200, content=b"{}")

    deadlines = Deadlines(identity_seconds=0.5, upstream_seconds=0.05, tool_seconds=0.5)
    runtime = make_runtime(
        contract,
        transport=httpx2.MockTransport(handler),
        deadlines=deadlines,
    )
    payload = await runtime.call_tool("list_cases", {})
    assert payload["error_code"] == "UPSTREAM_TIMEOUT"
    assert requests == ["/api/v1/auth/me", "/api/v1/cases"]
    assert cancelled == [True]


@pytest.mark.anyio
async def test_tool_deadline_cancels_inflight_request(contract: Contract) -> None:
    requests: list[str] = []
    cancelled: list[bool] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.url.path)
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        try:
            await anyio.sleep(5)
        except BaseException:
            cancelled.append(True)
            raise
        return httpx2.Response(status_code=200, content=b"{}")

    deadlines = Deadlines(identity_seconds=0.5, upstream_seconds=0.5, tool_seconds=0.08)
    runtime = make_runtime(
        contract,
        transport=httpx2.MockTransport(handler),
        deadlines=deadlines,
    )
    payload = await runtime.call_tool("list_cases", {})
    assert payload["error_code"] == "UPSTREAM_TIMEOUT"
    assert requests == ["/api/v1/auth/me", "/api/v1/cases"]
    assert cancelled == [True]


@pytest.mark.anyio
async def test_default_identity_deadline_is_two_seconds(contract: Contract) -> None:
    cancelled: list[bool] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        try:
            await anyio.sleep(10)
        except BaseException:
            cancelled.append(True)
            raise
        return httpx2.Response(status_code=200, content=b"{}")

    runtime = make_runtime(contract, transport=httpx2.MockTransport(handler))
    started = time.monotonic()
    payload = await runtime.call_tool("list_cases", {})
    elapsed = time.monotonic() - started
    assert payload["error_code"] == "UPSTREAM_TIMEOUT"
    assert cancelled == [True]
    assert 1.5 <= elapsed < 6.0


@pytest.mark.anyio
async def test_external_cancellation_propagates_and_returns_cancelled(contract: Contract) -> None:
    requests: list[str] = []
    cancelled: list[bool] = []
    entered_case = anyio.Event()
    result_box: list[dict[str, Any]] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.url.path)
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        entered_case.set()
        try:
            await anyio.sleep(10)
        except BaseException:
            cancelled.append(True)
            raise
        return _fixture_response("fixtures/upstream/case-detail-acme.json")

    runtime = make_runtime(contract, transport=httpx2.MockTransport(handler))

    async def run_call() -> None:
        result_box.append(await runtime.call_tool("get_case_summary", {"case_id": CASE_ID}))

    async with anyio.create_task_group() as task_group:
        task_group.start_soon(run_call)
        await entered_case.wait()
        await anyio.sleep(0.01)
        task_group.cancel_scope.cancel()

    assert result_box[0]["error_code"] == "CANCELLED"
    assert result_box[0]["correlation_id"] == FIXED_CORRELATION_ID
    assert requests == ["/api/v1/auth/me", f"/api/v1/cases/{CASE_ID}"]
    assert cancelled == [True]


@pytest.mark.anyio
async def test_oversized_identity_response_is_bounded(contract: Contract) -> None:
    requests: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.url.path)
        return httpx2.Response(status_code=200, content=b" " * 262145)

    runtime = make_runtime(contract, transport=httpx2.MockTransport(handler))
    payload = await runtime.call_tool("list_cases", {})
    assert payload["error_code"] == "OUTPUT_LIMIT_EXCEEDED"
    assert requests == ["/api/v1/auth/me"]


@pytest.mark.anyio
async def test_minimized_case_summary_output_bound_is_enforced(contract: Contract) -> None:
    upstream = load_fixture("fixtures/upstream/case-detail-acme.json")
    line = dict(upstream["ledger_lines"][0])
    line["line_id"] = "L-" + "A" * 62
    line["linked_clause_id"] = "C-" + "A" * 62
    upstream["ledger_lines"] = [dict(line) for _ in range(200)]
    upstream["contract_citations"] = upstream["contract_citations"][:1]
    assert compact_bytes(upstream) < 262144

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        return _json_response(upstream)

    runtime = make_runtime(contract, transport=httpx2.MockTransport(handler))
    payload = await runtime.call_tool("get_case_summary", {"case_id": CASE_ID})
    assert payload["error_code"] == "OUTPUT_LIMIT_EXCEEDED"


@pytest.mark.anyio
async def test_minimized_list_cases_output_bound_is_enforced(contract: Contract) -> None:
    upstream = load_fixture("fixtures/upstream/cases-list-acme.json")
    item = dict(upstream["items"][0])
    long_amount = "1" + "0" * 999
    item["invoice_total"] = long_amount
    item["matched_payable_total"] = long_amount
    item["variance_amount"] = long_amount
    upstream["items"] = [dict(item) for _ in range(20)]
    upstream["page"] = 1
    upstream["page_size"] = 20
    upstream["total"] = 20
    assert compact_bytes(upstream) < 262144

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        return _json_response(upstream)

    runtime = make_runtime(contract, transport=httpx2.MockTransport(handler))
    payload = await runtime.call_tool("list_cases", {"page_size": 20})
    assert payload["error_code"] == "OUTPUT_LIMIT_EXCEEDED"


@pytest.mark.anyio
async def test_audit_projection_normalizes_backend_timestamps_and_rejects_invalid(
    contract: Contract,
) -> None:
    audit = load_fixture("fixtures/upstream/case-audit-acme.json")
    audit["audit_events"][0]["created_at"] = "2026-12-20 00:00:00+00:00"
    audit["audit_events"][1]["created_at"] = "2026-12-20 05:30:05.123456+05:30"
    audit_response: Any = audit

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        if request.url.path == f"/api/v1/cases/{CASE_ID}":
            return _fixture_response("fixtures/upstream/case-detail-acme.json")
        if request.url.path == f"/api/v1/cases/{CASE_ID}/audit":
            return _json_response(audit_response)
        return httpx2.Response(status_code=500, content=b"")

    runtime = make_runtime(
        contract, transport=httpx2.MockTransport(handler), audit_enabled=True
    )
    payload = await runtime.call_tool("get_audit_summary", {"case_id": CASE_ID})
    assert payload == {
        "events": [
            {
                "event_kind": "HUMAN_DECISION",
                "occurred_at": "2026-12-20T00:00:00+00:00",
            },
            {
                "event_kind": "POLICY_BLOCKED",
                "occurred_at": "2026-12-20T05:30:05.123456+05:30",
            },
        ],
        "truncated": False,
    }

    for created_at in (
        "2026-12-20 00:00:00",
        "2026-12-20T00:00:00",
        "2026-12-20 00:00:00+00",
        "2026-12-20  00:00:00+00:00",
        "2026-12-20 00:00+00:00",
        "2026-12-20 00:00:00+00:00 trailing",
        "not-a-timestamp",
        123,
    ):
        invalid_audit = load_fixture("fixtures/upstream/case-audit-acme.json")
        invalid_audit["audit_events"][0]["created_at"] = created_at
        audit_response = invalid_audit
        runtime = make_runtime(
            contract, transport=httpx2.MockTransport(handler), audit_enabled=True
        )
        payload = await runtime.call_tool("get_audit_summary", {"case_id": CASE_ID})
        assert payload["error_code"] == "INVALID_UPSTREAM_RESPONSE"


@pytest.mark.anyio
async def test_upstream_invalid_values_fail_closed(contract: Contract) -> None:
    detail = load_fixture("fixtures/upstream/case-detail-acme.json")
    detail["case_summary"]["matched_payable_total"] = 1050.0

    async def float_handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        return _json_response(detail)

    runtime = make_runtime(contract, transport=httpx2.MockTransport(float_handler))
    payload = await runtime.call_tool("get_case_summary", {"case_id": CASE_ID})
    assert payload["error_code"] == "INVALID_UPSTREAM_RESPONSE"

    async def invalid_json(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v1/auth/me":
            return _fixture_response("fixtures/identity/auditor-acme.json")
        return httpx2.Response(status_code=200, content=b"{broken")

    runtime = make_runtime(contract, transport=httpx2.MockTransport(invalid_json))
    payload = await runtime.call_tool("list_cases", {})
    assert payload["error_code"] == "INVALID_UPSTREAM_RESPONSE"

    async def invalid_identity(request: httpx2.Request) -> httpx2.Response:
        return _json_response({"actor": {"sub": "x", "role": "auditor"}})

    runtime = make_runtime(contract, transport=httpx2.MockTransport(invalid_identity))
    payload = await runtime.call_tool("list_cases", {})
    assert payload["error_code"] == "ACCESS_DENIED"


@pytest.mark.anyio
async def test_get_only_adapter_rejects_unlisted_paths_and_params(contract: Contract) -> None:
    requests: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(status_code=200, content=b"{}")

    adapter = GetOnlyClient(
        make_config(),
        max_response_bytes=contract.upstream_response_bytes_max,
        transport=httpx2.MockTransport(handler),
    )
    for method in ("post", "put", "patch", "delete", "request", "head"):
        assert not hasattr(adapter, method)
    bad_paths = (
        "/api/v1/cases/../../admin",
        f"/api/v1/cases/{CASE_ID}/../audit",
        "/api/v1/auth/demo-token",
        "/api/v1/cases?x=1",
        "/api/v1/cases/11111111-1111-4111-8111-11111111111A",
        "http://127.0.0.1:8000/api/v1/cases",
    )
    for path in bad_paths:
        with pytest.raises(ValueError):
            await adapter.get(
                path,
                timeout_seconds=1.0,
                correlation_id=FIXED_CORRELATION_ID,
            )
    bad_params: tuple[tuple[tuple[str, str], ...], ...] = (
        (("min_variance", "10"),),
        (("status", "INGESTING"),),
        (("status", "HITL_PAUSED\n"),),
        (("currency", "usd"),),
        (("page", "201"),),
        (("page_size", "21"),),
        (("page", "0"),),
        (("page_size", "true"),),
        tuple(("status", "HITL_PAUSED") for _ in range(8)),
    )
    for params in bad_params:
        with pytest.raises(ValueError):
            await adapter.get(
                "/api/v1/cases",
                params=params,
                timeout_seconds=1.0,
                correlation_id=FIXED_CORRELATION_ID,
            )
    assert requests == []


@pytest.mark.anyio
async def test_no_cache_or_cookies_between_requests(contract: Contract) -> None:
    requests: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if request.url.path == "/api/v1/auth/me":
            return httpx2.Response(
                status_code=200,
                content=fixture_bytes("fixtures/identity/auditor-acme.json"),
                headers={
                    "Content-Type": "application/json",
                    "Set-Cookie": "session=should-not-persist",
                },
            )
        return _fixture_response("fixtures/upstream/cases-list-acme.json")

    runtime = make_runtime(contract, transport=httpx2.MockTransport(handler))
    await runtime.call_tool("list_cases", {})
    await runtime.call_tool("list_cases", {})
    assert [request.url.path for request in requests] == [
        "/api/v1/auth/me",
        "/api/v1/cases",
        "/api/v1/auth/me",
        "/api/v1/cases",
    ]
    for request in requests:
        assert "cookie" not in request.headers
        assert request.headers["authorization"] == f"Bearer {TEST_TOKEN}"
    assert not hasattr(runtime, "cache")
