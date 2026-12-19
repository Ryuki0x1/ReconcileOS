# ruff: noqa: S603, S607, S608 - test-owned Docker/backend commands and SQL
"""Opt-in live regression: MCP stdio -> FastAPI -> disposable PG16 (forced RLS).

Disabled by default. Enable with ``RECONCILEOS_MCP_LIVE_TEST=1`` and point
``RECONCILEOS_MCP_LIVE_BACKEND_PYTHON`` at a Python interpreter that has the
backend dependencies installed. All data, passwords and tokens are ephemeral
synthetic values created inside the test process and are never printed or persisted.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import pytest
from helpers import ACME_TENANT, MCP_ROOT, REPO_ROOT
from mcp import Client, StdioServerParameters
from reconcileos_mcp.server import SERVER_NAME

LIVE_ENABLED = os.environ.get("RECONCILEOS_MCP_LIVE_TEST") == "1"
pytestmark = pytest.mark.skipif(
    not LIVE_ENABLED,
    reason="opt-in live test: set RECONCILEOS_MCP_LIVE_TEST=1 and "
    "RECONCILEOS_MCP_LIVE_BACKEND_PYTHON to run",
)

PG_IMAGE = "pgvector/pgvector:1.0.0-pg16"
BACKEND_DIR = REPO_ROOT / "backend"
LEGACY_ERP_DIR = REPO_ROOT / "legacy_erp"
BOOTSTRAP_SCRIPT = REPO_ROOT / "postgres" / "init" / "01-roles-and-extensions.sh"

TENANT_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
CASE_A = "11111111-1111-4111-8111-111111111111"
CASE_B = "22222222-2222-4222-8222-222222222222"
POLICY_A = "aaaaaaaa-0000-4000-8000-000000000001"
POLICY_B = "bbbbbbbb-0000-4000-8000-000000000001"
IDEM_RECORD_A = "33333333-3333-4333-8333-333333333333"

SENTINEL_LINE_DESCRIPTION = "SENTINEL-LIVE-LINE-DESCRIPTION-DO-NOT-LEAK"
SENTINEL_CITATION_SECTION = "SENTINEL-LIVE-CITATION-SECTION-DO-NOT-LEAK"
SENTINEL_QUOTED_SPAN = "SENTINEL-LIVE-QUOTED-SPAN-DO-NOT-LEAK"
SENTINEL_EMAIL_BODY = "SENTINEL-LIVE-EMAIL-BODY-DO-NOT-LEAK"
SENTINEL_TIMELINE_REASON = "SENTINEL-LIVE-TIMELINE-REASON-DO-NOT-LEAK"
SENTINEL_LLM_RATIONALE = "SENTINEL-LIVE-LLM-RATIONALE-DO-NOT-LEAK"
SENTINEL_AUDIT_REASON = "SENTINEL-LIVE-AUDIT-REASON-DO-NOT-LEAK"
SENTINEL_AUDIT_STATE = "SENTINEL-LIVE-AUDIT-STATE-DO-NOT-LEAK"
SENTINEL_AUDIT_ACTOR = "SENTINEL-LIVE-AUDIT-ACTOR-DO-NOT-LEAK"
SENTINEL_AUDIT_CHECKPOINT = "SENTINEL-LIVE-AUDIT-CHECKPOINT-DO-NOT-LEAK"
SENTINEL_IDEM_KEY = "SENTINEL-LIVE-IDEM-KEY-DO-NOT-LEAK"
SENTINEL_POSTING = "SENTINEL-LIVE-POSTING-DO-NOT-LEAK"
SENTINEL_EVENT_HASH = "SENTINEL-LIVE-EVENT-HASH-DO-NOT-LEAK"
SENTINEL_REQUEST_HASH = "SENTINEL-LIVE-REQUEST-HASH-DO-NOT-LEAK"
SENTINEL_IDEM_RESPONSE = "SENTINEL-LIVE-IDEM-RESPONSE-DO-NOT-LEAK"
SENTINEL_INTERRUPT = "SENTINEL-LIVE-INTERRUPT-DO-NOT-LEAK"

AUDIT_ACTIONS = ("CASE_INGESTED", "LLM_PROPOSED", "HUMAN_DECISION", "POLICY_EVALUATED")
AUDIT_EVENT_COUNT = 22
ISO_TIMESTAMP = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})$"
)

PROVIDER_ENV_PREFIXES = (
    "RECONCILEOS_",
    "AZURE_",
    "OPENAI_",
    "LANGSMITH_",
    "LANGCHAIN_",
    "DATABASE_URL_",
    "JWT_",
    "WEBHOOK_",
    "LEGACY_ERP_",
)
PROVIDER_ENV_KEYS = frozenset({"APP_ENV", "DEMO_MODE", "LLM_PROVIDER"})


@dataclass
class LiveEnvironment:
    container_name: str
    base_url: str
    access_token: str = field(repr=False)
    backend_python: str
    backend_process: subprocess.Popen[str] | None = field(default=None, repr=False)


def _sanitized_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper in PROVIDER_ENV_KEYS or upper.startswith(PROVIDER_ENV_PREFIXES):
            continue
        env[key] = value
    if extra:
        env.update(extra)
    return env


def _redact(text: str, values: list[str]) -> str:
    for value in values:
        if value:
            text = text.replace(value, "<redacted>")
    return text


def _run(
    command: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=str(cwd) if cwd is not None else None,
        env=env,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _run_binary(
    command: list[str],
    *,
    env: dict[str, str] | None = None,
    input_bytes: bytes,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        env=env,
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        result.stdout.decode("utf-8", errors="replace"),
        result.stderr.decode("utf-8", errors="replace"),
    )


def _checked(
    step: str,
    result: subprocess.CompletedProcess[str],
    secrets_to_hide: list[str],
) -> str:
    if result.returncode != 0:
        detail = _redact(f"{result.stdout}\n{result.stderr}", secrets_to_hide)
        raise RuntimeError(
            f"{step} failed with exit code {result.returncode}: {detail[-2000:]}"
        )
    return result.stdout


def _docker(
    *args: str,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return _run(["docker", *args], env=env, input_text=input_text)


def _psql(container_name: str, sql: str, *, tuples_only: bool = False) -> str:
    args = ["exec", "-i", container_name, "psql", "--username", "postgres",
            "--dbname", "reconcileos", "-X", "-q", "-v", "ON_ERROR_STOP=1"]
    if tuples_only:
        args.extend(["-A", "-t"])
    result = _docker(*args, input_text=sql)
    return _checked("disposable postgres fixture SQL", result, [])


def _wait_for_postgres(container_name: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        probe = _docker(
            "exec",
            container_name,
            "psql",
            "--username",
            "postgres",
            "--dbname",
            "reconcileos",
            "-X",
            "-A",
            "-t",
            "-c",
            "SELECT 1",
        )
        if probe.returncode == 0 and probe.stdout.strip() == "1":
            return
        time.sleep(0.25)
    raise RuntimeError("disposable PostgreSQL did not become ready")


def _wait_for_ready(
    base_url: str,
    process: subprocess.Popen[str],
    secrets_to_hide: list[str],
    timeout: float = 30.0,
) -> None:
    deadline = time.monotonic() + timeout
    last_observation = "no response"
    with httpx2.Client(base_url=base_url, trust_env=False, timeout=2.0) as client:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                diagnostics = _process_output(process)
                raise RuntimeError(
                    f"FastAPI exited before becoming ready (exit code {process.returncode}): "
                    f"{_redact(diagnostics, secrets_to_hide)}"
                )
            try:
                response = client.get("/readyz")
                if response.status_code == 200:
                    return
                last_observation = f"HTTP {response.status_code}: {response.text[:200]}"
            except (httpx2.HTTPError, OSError) as exc:
                last_observation = type(exc).__name__
            time.sleep(0.2)
    process.terminate()
    diagnostics = _process_output(process)
    raise RuntimeError(
        f"FastAPI did not become ready ({last_observation}): "
        f"{_redact(diagnostics, secrets_to_hide)}"
    )


def _process_output(process: subprocess.Popen[str]) -> str:
    try:
        stdout, stderr = process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate(timeout=5)
    return f"stdout={stdout[-1000:]!r} stderr={stderr[-2000:]!r}"


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _mint_auditor_token(base_url: str) -> str:
    try:
        with httpx2.Client(base_url=base_url, trust_env=False, timeout=5.0) as client:
            response = client.post(
                "/api/v1/auth/demo-token",
                json={
                    "tenant_slug": "acme-industrial",
                    "role": "auditor",
                    "actor_suffix": "mcp-live-regression",
                },
            )
            if response.status_code != 200:
                raise RuntimeError("FastAPI did not issue the synthetic auditor token")
            payload = response.json()
    except (httpx2.HTTPError, OSError) as exc:
        raise RuntimeError("FastAPI did not issue the synthetic auditor token") from exc
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("FastAPI returned no synthetic auditor token")
    identity = payload.get("actor")
    tenant = payload.get("tenant")
    if (
        not isinstance(identity, dict)
        or identity.get("role") != "auditor"
        or not isinstance(tenant, dict)
        or tenant.get("id") != ACME_TENANT
    ):
        raise RuntimeError("synthetic auditor identity shape is unexpected")
    return token


def _sql_literal(value: str | None) -> str:
    if value is None:
        return "NULL"
    return "'" + value.replace("'", "''") + "'"


def _json_literal(value: Any) -> str:
    return _sql_literal(json.dumps(value, separators=(",", ":"))) + "::jsonb"


def _case_ledger() -> dict[str, Any]:
    return {
        "variance_basis": "three_way_line_delta",
        "erp_posting_id": f"{SENTINEL_POSTING}-CASE",
        "llm_proposal": {
            "recommended_action": "ESCALATE",
            "rationale": SENTINEL_LLM_RATIONALE,
            "cited_clause_ids": ["PRICE-1"],
            "confidence": "0.9000",
            "provider": "mock",
        },
        "lines": [
            {
                "line_id": "L-LIVE-01",
                "sku": "SKU-LIVE-01",
                "description": SENTINEL_LINE_DESCRIPTION,
                "unit": "EA",
                "invoice_qty": "100",
                "invoice_unit_price": "12.504",
                "invoice_amount": "1250.4000",
                "po_qty": "100",
                "po_unit_price": "10.000",
                "po_amount": "1000.0000",
                "receipt_qty": "100",
                "receipt_amount": None,
                "unit_price_pct_delta": "25.0400",
                "amount_delta": "250.4000",
                "received_qty_delta": "0",
                "evidence_status": "VARIANCE",
                "verdict": "PRICE_VARIANCE",
                "linked_clause_id": "PRICE-1",
            }
        ],
    }


def _case_citations(tenant_id: str) -> list[dict[str, Any]]:
    return [
        {
            "contract_title": "Synthetic Live Supply Agreement",
            "contract_version": "1.0",
            "tenant_id": tenant_id,
            "vendor_name": "Synthetic Live Vendor",
            "section": SENTINEL_CITATION_SECTION,
            "clause_id": "PRICE-1",
            "page_number": 1,
            "char_start": 0,
            "char_end": 48,
            "quoted_span": SENTINEL_QUOTED_SPAN,
            "similarity_score": "0.8125",
            "retrieved_at": "2026-12-20T00:00:00+00:00",
        }
    ]


def _case_email() -> dict[str, Any]:
    return {
        "message_id": "live-msg-001",
        "sender": "synthetic-vendor@example.test",
        "received_at": "2026-12-20T00:00:00+00:00",
        "subject": "Synthetic live fixture email",
        "untrusted_label": "Untrusted vendor text",
        "injection_status": "CLEAN",
        "detector_reason": None,
        "scanned_at": "2026-12-20T00:00:01+00:00",
        "sanitized_excerpt": SENTINEL_EMAIL_BODY,
        "full_plain_text_redacted": SENTINEL_EMAIL_BODY,
        "raw_span_reveal_allowed": True,
        "redacted_spans": [],
    }


def _case_timeline(thread_id: str) -> list[dict[str, Any]]:
    return [
        {
            "cursor_seq": 1,
            "node_name": "intake",
            "state": "completed",
            "attempt": 1,
            "started_at": "2026-12-20T00:00:00+00:00",
            "duration_ms": 0,
            "verdict": "HITL_PAUSED",
            "reason": SENTINEL_TIMELINE_REASON,
            "provider": "mock",
            "trace_id": thread_id,
            "trace_url": None,
            "interrupt_payload": {"note": SENTINEL_INTERRUPT},
            "erp_attempts": None,
        }
    ]


def _seed_sql() -> str:
    statements: list[str] = []
    for tenant_id, slug, short_code, name, policy_id in (
        (ACME_TENANT, "acme-industrial", "ACME", "Acme Industrial (Synthetic)", POLICY_A),
        (TENANT_B, "northstar-medtech", "NSTAR", "Northstar MedTech (Synthetic)", POLICY_B),
    ):
        statements.append(
            "INSERT INTO public.tenants (id, slug, short_code, name) VALUES "
            f"({_sql_literal(tenant_id)}, {_sql_literal(slug)}, "
            f"{_sql_literal(short_code)}, {_sql_literal(name)});"
        )
        statements.append(
            "INSERT INTO public.tenant_policies "
            "(id, tenant_id, version, auto_approve_max_amount, auto_approve_max_pct, "
            "threshold_combination_mode, inclusive_bounds, dual_approval_threshold_amount, "
            "required_approvals_high_value, eligible_approver_roles, updated_by) VALUES "
            f"({_sql_literal(policy_id)}, {_sql_literal(tenant_id)}, 1, 100, 2, 'AND', "
            "true, 10000, 2, ARRAY['finance_approver'], 'synthetic-live-fixture');"
        )

    for tenant_id, case_id, invoice_id, vendor, thread_id in (
        (
            ACME_TENANT,
            CASE_A,
            "INV-LIVE-ACME-0001",
            "Synthetic Acme Vendor",
            "thread-live-acme-1",
        ),
        (
            TENANT_B,
            CASE_B,
            "INV-LIVE-NORTHSTAR-0001",
            "Synthetic Northstar Vendor",
            "thread-live-northstar-1",
        ),
    ):
        ledger = _case_ledger()
        statements.append(
            "INSERT INTO public.exception_cases "
            "(id, tenant_id, external_invoice_id, vendor_name, po_number, currency, "
            "invoice_total, matched_payable_total, variance_amount, variance_pct, status, "
            "pause_reason, policy_version, checkpoint_version, workflow_thread_id, "
            "injection_status, detector_reason, required_approvals, approvals_json, "
            "ledger_json, citations_json, email_json, timeline_json, sla_deadline_at, "
            "synthetic_demo_data, llm_provider) VALUES ("
            f"{_sql_literal(case_id)}, {_sql_literal(tenant_id)}, "
            f"{_sql_literal(invoice_id)}, {_sql_literal(vendor)}, 'PO-LIVE-1001', 'USD', "
            "1250.4000, 1000.0000, 250.4000, 20.0320, 'HITL_PAUSED', 'PRICE_VARIANCE', "
            f"1, 1, {_sql_literal(thread_id)}, 'CLEAN', NULL, 1, '[]'::jsonb, "
            f"{_json_literal(ledger)}, {_json_literal(_case_citations(tenant_id))}, "
            f"{_json_literal(_case_email())}, {_json_literal(_case_timeline(thread_id))}, "
            "now() + interval '24 hours', true, 'mock');"
        )

    previous_hash = "GENESIS"
    for index in range(AUDIT_EVENT_COUNT):
        event_id = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"reconcileos-live-audit-{ACME_TENANT}-{index}")
        )
        action = AUDIT_ACTIONS[index % len(AUDIT_ACTIONS)]
        event_hash = f"{SENTINEL_EVENT_HASH}-{index}"
        before_state = {
            "status": "HITL_PAUSED",
            "note": f"{SENTINEL_AUDIT_STATE}-{index}",
        }
        after_state = {
            "status": "HITL_PAUSED",
            "note": f"{SENTINEL_AUDIT_STATE}-after-{index}",
        }
        statements.append(
            "INSERT INTO public.audit_events "
            "(event_id, tenant_id, case_id, actor_sub, actor_role, action, reason, "
            "before_state, after_state, policy_version, checkpoint_ref, idempotency_key, "
            "erp_posting_id, prev_hash, event_hash, created_at) VALUES ("
            f"{_sql_literal(event_id)}, {_sql_literal(ACME_TENANT)}, "
            f"{_sql_literal(CASE_A)}, {_sql_literal(f'{SENTINEL_AUDIT_ACTOR}-{index}')}, "
            f"'analyst', {_sql_literal(action)}, "
            f"{_sql_literal(f'{SENTINEL_AUDIT_REASON}-{index}')}, "
            f"{_json_literal(before_state)}, "
            f"{_json_literal(after_state)}, "
            f"1, {_sql_literal(f'{SENTINEL_AUDIT_CHECKPOINT}-{index}')}, "
            f"{_sql_literal(f'{SENTINEL_IDEM_KEY}-{index}')}, "
            f"{_sql_literal(f'{SENTINEL_POSTING}-{index}')}, "
            f"{_sql_literal(previous_hash)}, {_sql_literal(event_hash)}, "
            f"TIMESTAMPTZ '2026-12-20 00:00:00+00' + interval '{index} minutes');"
        )
        previous_hash = event_hash

    other_event = str(uuid.uuid5(uuid.NAMESPACE_URL, f"reconcileos-live-audit-{TENANT_B}"))
    statements.append(
        "INSERT INTO public.audit_events "
        "(event_id, tenant_id, case_id, actor_sub, actor_role, action, reason, "
        "before_state, after_state, policy_version, checkpoint_ref, idempotency_key, "
        "erp_posting_id, prev_hash, event_hash, created_at) VALUES ("
        f"{_sql_literal(other_event)}, {_sql_literal(TENANT_B)}, {_sql_literal(CASE_B)}, "
        "'synthetic-other-tenant', 'analyst', 'CASE_INGESTED', 'synthetic other tenant event', "
        "NULL, NULL, 1, 'synthetic-other-thread', 'synthetic-other-key', NULL, 'GENESIS', "
        f"{_sql_literal('synthetic-other-hash')}, TIMESTAMPTZ '2026-12-20 00:00:00+00');"
    )
    statements.append(
        "INSERT INTO public.idempotency_records "
        "(id, tenant_id, scope, idempotency_key, request_hash, outcome, attempt_generation, "
        "erp_posting_id, response_json) VALUES ("
        f"{_sql_literal(IDEM_RECORD_A)}, {_sql_literal(ACME_TENANT)}, "
        f"{_sql_literal(f'decision:{CASE_A}')}, "
        f"{_sql_literal(f'{SENTINEL_IDEM_KEY}-RECORD')}, {_sql_literal(SENTINEL_REQUEST_HASH)}, "
        "'ACCEPTED', 1, "
        f"{_sql_literal(f'{SENTINEL_POSTING}-RECORD')}, "
        f"{_json_literal({'note': SENTINEL_IDEM_RESPONSE})});"
    )
    return "\n".join(statements) + "\n"


def _tenant_a_snapshot(container_name: str) -> dict[str, Any]:
    sql = (
        "SELECT json_build_object("
        "'cases', COALESCE((SELECT json_agg(row_to_json(c) ORDER BY c.id) "
        "FROM public.exception_cases c WHERE c.tenant_id = "
        f"{_sql_literal(ACME_TENANT)}), '[]'::json), "
        "'audit_events', COALESCE((SELECT json_agg(row_to_json(a) ORDER BY a.seq_id) "
        "FROM public.audit_events a WHERE a.tenant_id = "
        f"{_sql_literal(ACME_TENANT)}), '[]'::json), "
        "'idempotency_records', COALESCE((SELECT json_agg(row_to_json(i) ORDER BY i.id) "
        "FROM public.idempotency_records i WHERE i.tenant_id = "
        f"{_sql_literal(ACME_TENANT)}), '[]'::json), "
        "'erp_intent_owners', COALESCE((SELECT json_agg(row_to_json(o) ORDER BY o.intent_id) "
        "FROM public.erp_intent_owners o WHERE o.tenant_id = "
        f"{_sql_literal(ACME_TENANT)}), '[]'::json))::text;\n"
    )
    output = _psql(container_name, sql, tuples_only=True).strip()
    payload = json.loads(output)
    if not isinstance(payload, dict):
        raise RuntimeError("unexpected disposable database snapshot shape")
    return payload


def _mcp_env(env: LiveEnvironment, *, audit_enabled: bool) -> dict[str, str]:
    child = _sanitized_env(
        {
            "PYTHONPATH": str(MCP_ROOT / "src"),
            "RECONCILEOS_API_BASE_URL": env.base_url,
            "RECONCILEOS_MCP_ACCESS_TOKEN": env.access_token,
            "RECONCILEOS_MCP_TENANT_ID": ACME_TENANT,
        }
    )
    if audit_enabled:
        child["RECONCILEOS_MCP_AUDIT_ENABLED"] = "true"
    else:
        child.pop("RECONCILEOS_MCP_AUDIT_ENABLED", None)
    return child


def _mcp_params(env: LiveEnvironment, *, audit_enabled: bool) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "reconcileos_mcp"],
        env=_mcp_env(env, audit_enabled=audit_enabled),
        cwd=str(REPO_ROOT),
    )


def _payload(result: Any) -> dict[str, Any]:
    parsed = json.loads(result.content[0].text)
    assert isinstance(parsed, dict)
    assert result.structured_content == parsed
    return parsed


def _backend_module_command(backend_python: str, module: str, *args: str) -> list[str]:
    wrapper = (
        "import asyncio, runpy, sys\n"
        "if hasattr(asyncio, 'WindowsSelectorEventLoopPolicy'):\n"
        "    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())\n"
        "name = sys.argv[1]\n"
        "sys.argv = [name, *sys.argv[2:]]\n"
        "runpy.run_module(name, run_name='__main__', alter_sys=True)\n"
    )
    return [backend_python, "-c", wrapper, module, *args]


def _backend_uvicorn_command(backend_python: str, port: int) -> list[str]:
    wrapper = (
        "import asyncio, sys, uvicorn\n"
        "if hasattr(asyncio, 'WindowsSelectorEventLoopPolicy'):\n"
        "    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())\n"
        "uvicorn.run('app.main:app', host='127.0.0.1', port=int(sys.argv[1]), "
        "log_level='warning', loop='none')\n"
    )
    return [backend_python, "-c", wrapper, str(port)]


def _start_live_environment() -> LiveEnvironment:
    docker = shutil.which("docker")
    if docker is None:
        pytest.fail("live test requires the docker CLI")
    configured_python = os.environ.get("RECONCILEOS_MCP_LIVE_BACKEND_PYTHON")
    if not configured_python:
        pytest.fail(
            "live test requires RECONCILEOS_MCP_LIVE_BACKEND_PYTHON with backend dependencies"
        )
    backend_python = configured_python
    if shutil.which(backend_python) is not None and not Path(backend_python).is_file():
        backend_python = shutil.which(backend_python) or backend_python
    if not Path(backend_python).is_file():
        pytest.fail("RECONCILEOS_MCP_LIVE_BACKEND_PYTHON does not exist")
    if not BOOTSTRAP_SCRIPT.is_file():
        pytest.fail("postgres bootstrap script is missing")

    postgres_pw = secrets.token_hex(24)
    migrator_pw = secrets.token_hex(24)
    app_pw = secrets.token_hex(24)
    checkpoint_pw = secrets.token_hex(24)
    jwt_secret = secrets.token_hex(32)
    erp_key = secrets.token_hex(24)
    secrets_to_hide = [postgres_pw, migrator_pw, app_pw, checkpoint_pw, jwt_secret, erp_key]
    container_name = f"rcos-mcp-live-{uuid.uuid4().hex[:12]}"
    verify_container = True
    backend_process: subprocess.Popen[str] | None = None
    token = ""

    backend_pythonpath = os.pathsep.join([str(BACKEND_DIR), str(LEGACY_ERP_DIR)])
    migration_env = _sanitized_env(
        {
            "PYTHONPATH": backend_pythonpath,
            "APP_ENV": "local",
            "DATABASE_URL_MIGRATOR": (
                f"postgresql+psycopg://reconcileos_migrator:{migrator_pw}"
                f"@127.0.0.1:{0}/reconcileos"
            ),
            "DATABASE_URL_CHECKPOINT_DDL": "",
            "LANGGRAPH_STRICT_MSGPACK": "true",
        }
    )
    try:
        preflight = _run(
            [
                backend_python,
                "-c",
                "import pathlib, fastapi, sqlalchemy, alembic, uvicorn, psycopg, app; "
                "print(pathlib.Path(app.__file__).resolve())",
            ],
            cwd=BACKEND_DIR,
            env=_sanitized_env({"PYTHONPATH": backend_pythonpath}),
        )
        preflight_output = _checked("backend Python preflight", preflight, secrets_to_hide)
        app_path = Path(preflight_output.strip().splitlines()[-1]).resolve()
        if not app_path.is_relative_to(BACKEND_DIR.resolve()):
            raise RuntimeError("backend Python did not import app from this checkout")

        docker_env = _sanitized_env({"POSTGRES_PASSWORD": postgres_pw})
        result = _run(
            [
                docker,
                "run",
                "-d",
                "--name",
                container_name,
                "--pull=never",
                "--tmpfs",
                "/var/lib/postgresql/data",
                "-p",
                "127.0.0.1::5432",
                "-e",
                "POSTGRES_DB=reconcileos",
                "-e",
                "POSTGRES_USER=postgres",
                "-e",
                "POSTGRES_PASSWORD",
                PG_IMAGE,
            ],
            env=docker_env,
        )
        _checked("disposable PostgreSQL start", result, secrets_to_hide)
        _wait_for_postgres(container_name)

        bootstrap_text = BOOTSTRAP_SCRIPT.read_text(encoding="utf-8").replace("\r\n", "\n")
        bootstrap_env = _sanitized_env(
            {
                "MIGRATOR_DB_PASSWORD": migrator_pw,
                "APP_DB_PASSWORD": app_pw,
                "CHECKPOINT_DB_PASSWORD": checkpoint_pw,
            }
        )
        bootstrap = _run_binary(
            ["docker", "exec", "-i", "-e", "MIGRATOR_DB_PASSWORD", "-e", "APP_DB_PASSWORD",
             "-e", "CHECKPOINT_DB_PASSWORD", container_name, "sh", "-s"],
            env=bootstrap_env,
            input_bytes=bootstrap_text.encode("utf-8"),
        )
        _checked("disposable role and extension bootstrap", bootstrap, secrets_to_hide)

        port_output = _checked(
            "disposable PostgreSQL port lookup",
            _docker("port", container_name, "5432/tcp"),
            secrets_to_hide,
        )
        match = re.search(r"127\.0\.0\.1:([0-9]{1,5})", port_output)
        if match is None:
            raise RuntimeError("disposable PostgreSQL loopback port is unavailable")
        pg_port = int(match.group(1))

        migrator_url = (
            f"postgresql+psycopg://reconcileos_migrator:{migrator_pw}"
            f"@127.0.0.1:{pg_port}/reconcileos"
        )
        app_url = (
            f"postgresql+psycopg://reconcileos_app:{app_pw}"
            f"@127.0.0.1:{pg_port}/reconcileos"
        )
        checkpoint_url = (
            f"postgresql://reconcileos_checkpoint:{checkpoint_pw}"
            f"@127.0.0.1:{pg_port}/reconcileos?options=-csearch_path%3Dlanggraph_cp"
        )
        checkpoint_ddl_url = (
            f"postgresql://reconcileos_migrator:{migrator_pw}"
            f"@127.0.0.1:{pg_port}/reconcileos?options=-csearch_path%3Dlanggraph_cp"
        )
        secrets_to_hide.extend([migrator_url, app_url, checkpoint_url, checkpoint_ddl_url])

        migration_env = _sanitized_env(
            {
                "PYTHONPATH": backend_pythonpath,
                "APP_ENV": "local",
                "DATABASE_URL_MIGRATOR": migrator_url,
                "DATABASE_URL_CHECKPOINT_DDL": checkpoint_ddl_url,
                "LANGGRAPH_STRICT_MSGPACK": "true",
            }
        )
        migrate = _run(
            _backend_module_command(backend_python, "alembic", "upgrade", "head"),
            cwd=BACKEND_DIR,
            env=migration_env,
        )
        _checked("alembic upgrade head", migrate, secrets_to_hide)
        bootstrap_cp = _run(
            _backend_module_command(backend_python, "app.db.bootstrap_checkpoints"),
            cwd=BACKEND_DIR,
            env=migration_env,
        )
        _checked("checkpoint bootstrap", bootstrap_cp, secrets_to_hide)
        _psql(container_name, _seed_sql())

        api_port = _free_loopback_port()
        base_url = f"http://127.0.0.1:{api_port}"
        api_env = _sanitized_env(
            {
                "PYTHONPATH": backend_pythonpath,
                "APP_ENV": "local",
                "DEMO_MODE": "true",
                "DATABASE_URL_APP": app_url,
                "DATABASE_URL_MIGRATOR": migrator_url,
                "DATABASE_URL_CHECKPOINT": checkpoint_url,
                "DATABASE_URL_CHECKPOINT_DDL": checkpoint_ddl_url,
                "JWT_SECRET_KEY": jwt_secret,
                "JWT_ISSUER": "reconcileos",
                "JWT_AUDIENCE": "reconcileos-api",
                "JWT_EXPIRE_MINUTES": "5",
                "LEGACY_ERP_BASE_URL": "http://127.0.0.1:9",
                "LEGACY_ERP_API_KEY": erp_key,
                "LLM_PROVIDER": "mock",
                "LANGSMITH_TRACING": "false",
                "LANGCHAIN_TRACING_V2": "false",
                "LANGGRAPH_STRICT_MSGPACK": "true",
            }
        )
        backend_process = subprocess.Popen(
            _backend_uvicorn_command(backend_python, api_port),
            cwd=str(BACKEND_DIR),
            env=api_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        _wait_for_ready(base_url, backend_process, secrets_to_hide)
        token = _mint_auditor_token(base_url)
        secrets_to_hide.append(token)
        environment = LiveEnvironment(
            container_name=container_name,
            base_url=base_url,
            access_token=token,
            backend_python=backend_python,
            backend_process=backend_process,
        )
        verify_container = False
        return environment
    finally:
        if verify_container:
            if backend_process is not None:
                _stop_process(backend_process)
            _cleanup_container(container_name)


def _stop_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            stream.close()


def _cleanup_container(container_name: str) -> None:
    subprocess.run(
        ["docker", "rm", "-f", container_name],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@pytest.fixture(scope="session")
def live_environment() -> Any:
    environment = _start_live_environment()
    try:
        yield environment
    finally:
        if environment.backend_process is not None:
            _stop_process(environment.backend_process)
        _cleanup_container(environment.container_name)


@pytest.mark.anyio
async def test_live_mcp_stdio_list_read_and_tenant_isolation(
    live_environment: LiveEnvironment,
) -> None:
    env = live_environment
    token = env.access_token
    base_url = env.base_url
    headers = {"Authorization": f"Bearer {token}"}

    async with httpx2.AsyncClient(
        base_url=base_url, headers=headers, trust_env=False, timeout=10.0
    ) as api:
        me = await api.get("/api/v1/auth/me")
        assert me.status_code == 200
        me_payload = me.json()
        assert me_payload["actor"]["role"] == "auditor"
        assert me_payload["tenant"]["id"] == ACME_TENANT

        raw_detail_a = await api.get(f"/api/v1/cases/{CASE_A}")
        assert raw_detail_a.status_code == 200
        raw_detail_a_text = raw_detail_a.text
        for sentinel in (
            SENTINEL_LINE_DESCRIPTION,
            SENTINEL_CITATION_SECTION,
            SENTINEL_QUOTED_SPAN,
            SENTINEL_EMAIL_BODY,
            SENTINEL_TIMELINE_REASON,
            SENTINEL_LLM_RATIONALE,
            SENTINEL_INTERRUPT,
        ):
            assert sentinel in raw_detail_a_text
        assert token not in raw_detail_a_text

        raw_detail_b = await api.get(f"/api/v1/cases/{CASE_B}")
        assert raw_detail_b.status_code == 404

    async with Client(
        _mcp_params(env, audit_enabled=False), read_timeout_seconds=20.0
    ) as default_client:
        assert default_client.server_info is not None
        assert default_client.server_info.name == SERVER_NAME
        listed = await default_client.list_tools()
        assert [tool.name for tool in listed.tools] == [
            "list_cases",
            "get_case_summary",
            "get_audit_summary",
        ]
        assert all(
            tool.annotations is not None
            and tool.annotations.read_only_hint is True
            and tool.annotations.destructive_hint is False
            for tool in listed.tools
        )

        list_result = await default_client.call_tool("list_cases", {})
        assert list_result.is_error is False
        list_payload = _payload(list_result)
        assert list_payload["page"] == 1
        assert list_payload["total"] == 1
        assert [item["case_id"] for item in list_payload["items"]] == [CASE_A]
        assert list_payload["items"][0]["status"] == "HITL_PAUSED"
        assert list_payload["items"][0]["currency"] == "USD"
        list_text = list_result.content[0].text
        assert CASE_B not in list_text
        assert "SENTINEL-" not in list_text
        assert token not in list_text

        summary_result = await default_client.call_tool(
            "get_case_summary", {"case_id": CASE_A}
        )
        assert summary_result.is_error is False
        summary_payload = _payload(summary_result)
        assert summary_payload["status"] == "HITL_PAUSED"
        assert summary_payload["currency"] == "USD"
        assert summary_payload["line_differences"][0]["line_id"] == "L-LIVE-01"
        assert summary_payload["line_differences"][0]["verdict"] == "PRICE_VARIANCE"
        assert summary_payload["citation_identifiers"] == [
            {"clause_id": "PRICE-1", "page_number": 1}
        ]
        summary_text = summary_result.content[0].text
        for sentinel in (
            SENTINEL_LINE_DESCRIPTION,
            SENTINEL_CITATION_SECTION,
            SENTINEL_QUOTED_SPAN,
            SENTINEL_EMAIL_BODY,
            SENTINEL_TIMELINE_REASON,
            SENTINEL_LLM_RATIONALE,
            SENTINEL_INTERRUPT,
        ):
            assert sentinel not in summary_text
        assert token not in summary_text

        cross_tenant_summary = await default_client.call_tool(
            "get_case_summary", {"case_id": CASE_B}
        )
        assert cross_tenant_summary.is_error is True
        cross_tenant_payload = _payload(cross_tenant_summary)
        assert cross_tenant_payload["error_code"] == "CASE_NOT_FOUND"
        assert CASE_B not in cross_tenant_payload["message"]

@pytest.mark.anyio
async def test_live_audit_default_off_and_redacted_opt_in(
    live_environment: LiveEnvironment,
) -> None:
    env = live_environment
    token = env.access_token
    headers = {"Authorization": f"Bearer {token}"}

    async with httpx2.AsyncClient(
        base_url=env.base_url, headers=headers, trust_env=False, timeout=10.0
    ) as api:
        raw_audit_a = await api.get(f"/api/v1/cases/{CASE_A}/audit")
        assert raw_audit_a.status_code == 200
        raw_audit_a_text = raw_audit_a.text
        for sentinel in (
            SENTINEL_AUDIT_REASON,
            SENTINEL_AUDIT_STATE,
            SENTINEL_AUDIT_ACTOR,
            SENTINEL_AUDIT_CHECKPOINT,
            SENTINEL_IDEM_KEY,
            SENTINEL_POSTING,
            SENTINEL_EVENT_HASH,
            SENTINEL_REQUEST_HASH,
            SENTINEL_IDEM_RESPONSE,
        ):
            assert sentinel in raw_audit_a_text
        raw_audit_a_payload = raw_audit_a.json()
        assert len(raw_audit_a_payload["audit_events"]) == AUDIT_EVENT_COUNT
        assert len(raw_audit_a_payload["idempotency_records"]) == 1
        assert token not in raw_audit_a_text

        raw_audit_b = await api.get(f"/api/v1/cases/{CASE_B}/audit")
        assert raw_audit_b.status_code == 404

    async with Client(
        _mcp_params(env, audit_enabled=False), read_timeout_seconds=20.0
    ) as default_client:
        assert default_client.server_info is not None
        assert default_client.server_info.name == SERVER_NAME
        listed = await default_client.list_tools()
        assert [tool.name for tool in listed.tools] == [
            "list_cases",
            "get_case_summary",
            "get_audit_summary",
        ]
        audit_off = await default_client.call_tool(
            "get_audit_summary", {"case_id": CASE_A}
        )
        assert audit_off.is_error is True
        audit_off_payload = _payload(audit_off)
        assert audit_off_payload["error_code"] == "ACCESS_DENIED"
        assert token not in audit_off.content[0].text

    async with Client(
        _mcp_params(env, audit_enabled=True), read_timeout_seconds=20.0
    ) as audit_client:
        assert audit_client.server_info is not None
        assert audit_client.server_info.name == SERVER_NAME
        listed = await audit_client.list_tools()
        assert [tool.name for tool in listed.tools] == [
            "list_cases",
            "get_case_summary",
            "get_audit_summary",
        ]
        cross_tenant_audit = await audit_client.call_tool(
            "get_audit_summary", {"case_id": CASE_B}
        )
        assert cross_tenant_audit.is_error is True
        assert _payload(cross_tenant_audit)["error_code"] == "CASE_NOT_FOUND"

        audit_ok = await audit_client.call_tool(
            "get_audit_summary", {"case_id": CASE_A}
        )
        assert audit_ok.is_error is False, audit_ok.content[0].text
        audit_payload = _payload(audit_ok)
        assert set(audit_payload) == {"events", "truncated"}
        assert audit_payload["truncated"] is True
        assert len(audit_payload["events"]) == 20
        expected_actions = [
            AUDIT_ACTIONS[index % len(AUDIT_ACTIONS)] for index in range(20)
        ]
        assert [event["event_kind"] for event in audit_payload["events"]] == expected_actions
        for event in audit_payload["events"]:
            assert set(event) == {"event_kind", "occurred_at"}
            assert ISO_TIMESTAMP.fullmatch(event["occurred_at"])
        audit_text = audit_ok.content[0].text
        for sentinel in (
            SENTINEL_AUDIT_REASON,
            SENTINEL_AUDIT_STATE,
            SENTINEL_AUDIT_ACTOR,
            SENTINEL_AUDIT_CHECKPOINT,
            SENTINEL_IDEM_KEY,
            SENTINEL_POSTING,
            SENTINEL_EVENT_HASH,
            SENTINEL_REQUEST_HASH,
            SENTINEL_IDEM_RESPONSE,
            SENTINEL_LINE_DESCRIPTION,
            SENTINEL_EMAIL_BODY,
        ):
            assert sentinel not in audit_text
        assert token not in audit_text


@pytest.mark.anyio
async def test_live_fastapi_rejects_auditor_mutation_with_zero_side_effects(
    live_environment: LiveEnvironment,
) -> None:
    env = live_environment
    token = env.access_token
    headers = {"Authorization": f"Bearer {token}"}
    before_mutation_snapshot = _tenant_a_snapshot(env.container_name)

    async with httpx2.AsyncClient(
        base_url=env.base_url, headers=headers, trust_env=False, timeout=10.0
    ) as api:
        detail_before = await api.get(f"/api/v1/cases/{CASE_A}")
        audit_before = await api.get(f"/api/v1/cases/{CASE_A}/audit")
        assert detail_before.status_code == 200
        assert audit_before.status_code == 200

        approve_denied = await api.post(
            f"/api/v1/cases/{CASE_A}/decisions",
            headers={"X-Idempotency-Key": "live-auditor-approve-denied"},
            json={
                "decision": "APPROVE_POST",
                "note": "Valid synthetic approval attempt",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
            },
        )
        assert approve_denied.status_code == 403
        approve_payload = approve_denied.json()
        assert approve_payload["error_code"] == "CAPABILITY_DENIED"
        assert token not in approve_denied.text

        escalate_denied = await api.post(
            f"/api/v1/cases/{CASE_A}/decisions",
            headers={"X-Idempotency-Key": "live-auditor-escalate-denied"},
            json={
                "decision": "ESCALATE",
                "note": "Valid synthetic escalation attempt",
                "expected_checkpoint_version": 1,
                "expected_policy_version": 1,
                "escalation_target": "synthetic-escalation-queue",
            },
        )
        assert escalate_denied.status_code == 403
        escalate_payload = escalate_denied.json()
        assert escalate_payload["error_code"] == "CAPABILITY_DENIED"
        assert token not in escalate_denied.text

        detail_after = await api.get(f"/api/v1/cases/{CASE_A}")
        audit_after = await api.get(f"/api/v1/cases/{CASE_A}/audit")
        assert detail_after.status_code == 200
        assert audit_after.status_code == 200
        assert detail_after.json() == detail_before.json()
        assert audit_after.json() == audit_before.json()

    assert _tenant_a_snapshot(env.container_name) == before_mutation_snapshot
