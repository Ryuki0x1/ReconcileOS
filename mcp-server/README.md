# ReconcileOS optional read-only MCP server (Phase 4 Wave 2B)

Optional standalone **stdio** MCP server implemented with the official Python MCP SDK. It is a GET-only adapter to the configured local FastAPI backend and exposes exactly three fixed, read-only tools: `list_cases`, `get_case_summary` and `get_audit_summary`. FastAPI remains authoritative. There are no write, approval, simulation, policy, ERP or generic HTTP tools.

This package lives entirely under `mcp-server/` outside `mcp-server/contracts/`. It does not modify the backend, contracts, deployment or shared configuration. Tool inputs, outputs, identity shape, limits and error messages are loaded at runtime from the pinned files in `mcp-server/contracts/` (`contract.json`, schemas and fixtures).

## Pinned SDK and dependency versions

Verified environment: **Python 3.15.2** on Windows (PowerShell), pip 26.3, packages from the existing published PyPI registry only. Full transitive pins are in [`requirements.lock`](requirements.lock) (runtime) and [`requirements-dev.lock`](requirements-dev.lock) (runtime + dev/test). Lockfiles were generated with `pip freeze` from clean PyPI installs; Windows-only dependencies carry `sys_platform == "win32"` markers.

| Component | Exact version | Source |
| --- | --- | --- |
| Official MCP Python SDK (`mcp`) | `2.4.0` | PyPI |
| MCP wire types (`mcp-types`) | `2.4.0` | PyPI (SDK dependency) |
| HTTP client (`httpx2`) | `2.18.1` | PyPI |
| Async runtime (`anyio`) | `4.16.0` | PyPI |
| Schema validation (`jsonschema`) | `4.26.0` | PyPI |
| Pydantic | `2.14.4` | PyPI (SDK dependency) |
| PyJWT[crypto] | `2.15.1` / `cryptography==51.0.1` | PyPI (SDK dependency) |
| `pytest` | `9.2.0` | PyPI (dev) |
| `ruff` | `0.17.7` | PyPI (dev) |
| `mypy` | `2.4.1` | PyPI (dev) |
| `types-jsonschema` | `4.26.0.20261006` | PyPI (dev) |

`mcp-server/pyproject.toml` declares the same direct pins and `requires-python = ">=3.12"`.

## Install and commands

From the repository root (PowerShell; substitute `.venv\Scripts\python.exe` with `.venv/bin/python` on POSIX):

```powershell
# Fresh isolated environment with exact locked versions (runtime only: requirements.lock)
python -m venv mcp-server\.venv
mcp-server\.venv\Scripts\python.exe -m pip install -r mcp-server\requirements-dev.lock

# Read-only contract validation (stdlib only, no dependencies)
python mcp-server/contracts/validate_contract.py

# Package tests (58 pinned contract scenarios + mocked HTTP, security and real SDK tests)
mcp-server\.venv\Scripts\python.exe -m pytest -c mcp-server/pyproject.toml mcp-server/tests -v

# Lint and strict types
mcp-server\.venv\Scripts\ruff.exe check --config mcp-server/pyproject.toml mcp-server/src mcp-server/tests
mcp-server\.venv\Scripts\python.exe -m mypy --strict --config-file mcp-server/pyproject.toml mcp-server/src
```

Standalone stdio launch from the repository checkout (no editable install required):

```powershell
$env:PYTHONPATH = "mcp-server/src"
# Set the four RECONCILEOS_* variables from a protected launcher first (see below).
mcp-server\.venv\Scripts\python.exe -m reconcileos_mcp
```

Alternatively `mcp-server\.venv\Scripts\python.exe -m pip install --no-deps -e mcp-server` installs the `reconcileos-mcp` console script. The runtime resolves `contracts/` next to `mcp-server/src`; running from the repository checkout or an editable install is required, otherwise startup fails closed.

## Configuration (protected launcher environment only)

| Variable | Required | Meaning |
| --- | --- | --- |
| `RECONCILEOS_API_BASE_URL` | yes | Loopback FastAPI base URL (`http://` or `https://`; host must be `localhost`, `127.0.0.1` or `::1`; no userinfo, path prefix, query or fragment; no trailing slash required). |
| `RECONCILEOS_MCP_ACCESS_TOKEN` | yes | Dedicated, short-lived, tenant-bound **auditor** bearer credential supplied by the protected launcher. Never accepted from tool arguments, never written to stdout, errors or logs. |
| `RECONCILEOS_MCP_TENANT_ID` | yes | Canonical lowercase UUID of the tenant bound to this process. Must match verified `/api/v1/auth/me` `tenant.id`. |
| `RECONCILEOS_MCP_AUDIT_ENABLED` | no | Audit summary is **disabled by default**. Enabled only when the value is exactly `true`; absent or any other value keeps `get_audit_summary` denied. |

`mcp-server/.env.example` contains placeholders only. Missing or malformed configuration fails startup closed (exit 2, safe message on stderr). Client-selected tenant, role, token, URL or action arguments are rejected by strict schemas.

## Tool behavior and authorization gates

Every tool call first verifies the launcher credential via `GET /api/v1/auth/me` (2 s deadline, response body cap 262144 bytes, no shared cache), validates the strict identity schema, requires `actor.role == "auditor"`, requires verified `tenant.id == RECONCILEOS_MCP_TENANT_ID`, then checks tool capability (`read_evidence` for list/summary, `read_audit` for audit). Absent, malformed, expired (401), non-auditor, mismatched-tenant or non-200 identity fails closed before any case GET.

| Tool | Upstream fixed GET | Output allowlist / bounds |
| --- | --- | --- |
| `list_cases` | `/api/v1/cases` with allowlisted query only: repeated `status`, `currency`, `page` (1..200), `page_size` (1..20, defaults to backend `1`/`20`). No variance/SLA/sort filters. | `page`, `total`, max 20 items of `case_id`, `status`, `currency`, `invoice_total`, `matched_payable_total`, `variance_amount`. Amounts stay decimal strings. Max 16384 compact UTF-8 bytes. |
| `get_case_summary` | `/api/v1/cases/{case_id}` for canonical lowercase UUID only. | `status`, `currency`, `matched_payable_total`, max 200 `line_differences` (`line_id`, `evidence_status`, `verdict`, `amount_delta`, `received_qty_delta`, `unit_price_pct_delta`, `linked_clause_id`), max 50 `citation_identifiers` (`clause_id`, `page_number` only; free-text `section` dropped). Emails, quoted spans, descriptions, notes, timelines, proposals and authority fields are excluded. Max 32768 bytes. |
| `get_audit_summary` | Disabled by default. Requires opt-in `true`, verified auditor, global `capabilities.read_audit == true`, **and** a pre-audit `GET /api/v1/cases/{case_id}` whose `tenant_id` equals the verified tenant, `case_summary.id` equals the requested case ID and `allowed_actions.read_audit === true`. Any absent/mismatched/malformed/false detail fails `ACCESS_DENIED` without calling the audit endpoint. Then `GET /api/v1/cases/{case_id}/audit`. | First 20 events in backend order as `events:[{event_kind, occurred_at}]` plus `truncated`. Raw records, reasons, state payloads, hashes, actor identifiers, idempotency keys/records and request hashes are excluded. Max 16384 bytes. |

Additional transport and safety controls:

- Fixed-path **GET-only** adapter (`GetOnlyClient.get`); paths and query keys are validated at the HTTP layer. No generic proxy and no mutation methods exist.
- `follow_redirects=False` on the client and request; `trust_env=False` (no proxy environment credentials). A fresh `httpx2.AsyncClient` is created per request, so cookies, sessions and caches are never shared across requests or tool calls.
- Deadlines: identity 2 s, each upstream GET 5 s, whole tool call 8 s. Cancellation propagates to the in-flight request and returns `CANCELLED`; zero retries.
- Upstream body reads are streamed and capped at 262144 bytes; minimized compact UTF-8 JSON outputs are bounded per tool. Decimal strings and strict JSON types are preserved (JSON floats rejected for consumed fields).
- Errors cross the MCP boundary only as `{error_code, message, correlation_id}` with fixed messages from `contract.json`; no upstream body, token, argument echo, detail field or stack trace. Correlation IDs match `^[A-Za-z0-9._-]{1,128}$`, are sent as `X-Correlation-ID`, and diagnostics on **stderr** contain only correlation ID, safe tool name and error code.
- Stdout is reserved for MCP protocol messages. Logging is configured on stderr only.

## Tests and verification evidence

`mcp-server/tests/` contains:

- All **58 pinned fixture scenarios** from `contracts/fixtures/scenarios.json` executed by the real runtime against synthetic `httpx2.MockTransport` HTTP responses: allowed list/summary/audit across Acme, Northstar and registered non-demo Globex tenants; both tenant denials (identity/tenant mismatch `ACCESS_DENIED` and cross-tenant RLS miss `CASE_NOT_FOUND`); analyst/finance/tenant-admin denials; absent/expired/mismatched identity; omitted free-text and citation-section sentinel non-leakage; raw audit redaction; timeout/transport/5xx mappings; missing fields and oversize bodies; 262144-byte audit preflight boundary allowed and 262145-byte preflight rejected `OUTPUT_LIMIT_EXCEEDED` before tenant checks or audit GET; audit opt-out and case-specific preflight denials; malformed IDs/extra args/pagination; unknown write tools and generic proxy rejection; pre-call cancellation.
- **Real SDK in-process tests** using `mcp.Client(server)` for initialize/list/call, exact schema/annotation exposure, allowed/denied tool calls, redaction and error payloads.
- **Standalone stdio test** launching `python -m reconcileos_mcp` through the SDK stdio client against a synthetic loopback HTTP server with fixtures only (verifies stdout protocol purity).
- **Opt-in live local regression** (`tests/test_live_pg_fastapi.py`, skipped by default) exercising the real SDK stdio client against the existing FastAPI app on loopback with disposable PostgreSQL 16 forced RLS. See the dedicated section below.
- Config/contract strictness, strict pattern/integer schema checks, redirect refusal, GET-only/query allowlist enforcement, cookie/cache isolation, token non-logging, deadline/cancellation propagation, oversize identity/output bounds and invalid upstream value fail-closed tests.

Default tests use only synthetic fixtures and tokens; no live credentials, databases or external services are used. The opt-in live test uses a disposable local PostgreSQL container and synthetic fixtures only as described below.

## Opt-in live local regression (FastAPI + disposable PG16)

`mcp-server/tests/test_live_pg_fastapi.py` is a separate, explicitly opt-in integration regression. It is skipped unless `RECONCILEOS_MCP_LIVE_TEST=1`. When enabled it:

1. Starts an ephemeral container from the existing local `pgvector/pgvector:1.0.0-pg16` image (`--pull=never`, `--tmpfs`, no host mounts, no shared database) on a random loopback port, applies `postgres/init/01-roles-and-extensions.sh`, runs `alembic upgrade head` and `app.db.bootstrap_checkpoints` from this checkout with `PYTHONPATH` pointed at this checkout, and seeds synthetic two-tenant fixtures (including sentinel text in private/free-text fields and 22 synthetic audit events).
2. Starts the existing `app.main:app` with uvicorn on `127.0.0.1` with `DEMO_MODE=true`, `LLM_PROVIDER=mock`, tracing disabled, and all external-provider/credential environment variables stripped. It mints one dedicated synthetic short-lived (`JWT_EXPIRE_MINUTES=5`) auditor credential for the Acme synthetic tenant via `/api/v1/auth/demo-token`; no other role credentials are minted. All database passwords, JWT secrets and the auditor token are generated in memory at runtime and never printed or persisted.
3. Exercises the real MCP SDK stdio client (`Client` initialize, tool list, and calls to `python -m reconcileos_mcp`):
   - `list_cases` returns only the Acme fixture and `get_case_summary` reads that case while omitting synthetic line/citation/email/timeline/LLM sentinels.
   - Second-tenant isolation: the Acme auditor gets `CASE_NOT_FOUND`/HTTP 404 for the Northstar case and audit, and `list_cases` never returns the second tenant's case.
   - Audit is disabled when `RECONCILEOS_MCP_AUDIT_ENABLED` is absent (`ACCESS_DENIED`).
   - With `RECONCILEOS_MCP_AUDIT_ENABLED=true`, `get_audit_summary` is expected to return only first-20 event kinds/times with `truncated=true` and no raw reasons, states, actors, hashes, idempotency or posting sentinels (while the raw FastAPI audit endpoint is checked to contain those sentinels).
   - The existing FastAPI rejects valid `APPROVE_POST` and `ESCALATE` mutation requests with the same auditor credential as `403 CAPABILITY_DENIED`, and the case detail, audit response and PostgreSQL tenant-A case/audit/idempotency snapshot are byte-for-byte unchanged (zero side effects).
4. Stops its backend subprocess and removes only its own container in teardown.

Requirements: local Docker with `pgvector/pgvector:1.0.0-pg16` already present, the MCP test environment (`.venv`), and a Python interpreter with backend dependencies (FastAPI, SQLAlchemy, psycopg, Alembic, uvicorn, LangGraph) supplied through `RECONCILEOS_MCP_LIVE_BACKEND_PYTHON`. The test points that interpreter at this checkout's `backend/` and `legacy_erp/` automatically. Example (PowerShell):

```powershell
$env:PYTHONPATH = "mcp-server/src"
$env:RECONCILEOS_MCP_LIVE_TEST = "1"
$env:RECONCILEOS_MCP_LIVE_BACKEND_PYTHON = "C:\path\to\backend-python.exe"
mcp-server\.venv\Scripts\python.exe -m pytest -c mcp-server/pyproject.toml mcp-server/tests/test_live_pg_fastapi.py -v
```

On Windows the test wraps the backend subprocesses to select `WindowsSelectorEventLoopPolicy` for async psycopg; no production code, shim files or host mounts are used.

## Known limitations / deferred integration

- Live local FastAPI + PostgreSQL forced-RLS end-to-end run and backend mutation-denial exercise are opt-in only (`test_live_pg_fastapi.py`) and are not part of the default 129-test suite. Until backend audit timestamps use the pinned ISO 8601 form, the live audit opt-in check fails closed with `INVALID_UPSTREAM_RESPONSE` because FastAPI's `/api/v1/cases/{case_id}/audit` returns event `created_at` as `"YYYY-MM-DD HH:MM:SS+00:00"` (space separator from `str(datetime)`), while the pinned MCP audit output schema requires a `T` separator; list/read, second-tenant isolation, audit default-off and auditor mutation-denial zero-side-effect live checks pass. Backend RBAC remains authoritative and unchanged.
- The live regression was exercised on Windows only in this lane; Linux CI execution is not yet recorded. Network/TLS transport, remote hosting and real local API testing beyond the opt-in test remain deferred; contract README defers network/TLS transport under forced RLS.
- Remote transport, OAuth audience/consent, credential issuance/rotation, multi-user hosting and production monitoring are out of scope. Deployment is one stdio process per authorized user with a dedicated short-lived tenant-bound auditor credential from a protected launcher.
- Audit summary returns only the first 20 event kinds/times with `truncated=true` and has no pagination; `list_cases` intentionally caps `page_size` at 20 and omits variance/SLA/sort filters.
- The base URL is restricted to loopback hosts; the lockfiles were generated on Windows/Python 3.15.2 (Windows-only dependencies are marked) and should be re-verified on Linux CI before use there.
