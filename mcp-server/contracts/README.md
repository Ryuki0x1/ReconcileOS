# Phase 4 Wave 1B · Read-only MCP contract

Contract-only package for the optional local stdio MCP server. **No runtime, SDK, dependency or backend changes** are included. Base proposal: `19f8998`; planning base pinned by this lane: `e277c0bfc84765dba82db4af6de301c283490ec2`. Source file SHA-256 pins and symbols live in `contract.json`, pinned to integrated backend baseline `a55afecfd8c0922ea9543b5f583e0475aa1a0319`; `validate_contract.py` re-checks them without ever rewriting pins or sources.

Source-pin rule: each SHA-256 is computed over the source file bytes at `a55afecfd8c0922ea9543b5f583e0475aa1a0319` after replacing CRLF (`0x0D 0x0A`) with LF (`0x0A`) only. Validation applies the same CRLF-to-LF normalization to working-tree bytes, so both Windows CRLF checkouts and LF archives validate; no other whitespace changes are made, and any semantic or other whitespace change fails validation.

Run validation with existing Python stdlib only (no install, no network, no database):

```powershell
python mcp-server/contracts/validate_contract.py
```

## Source mapping (exact v1 backend fields)

`contract.json` pins `backend/app/api/cases.py`, `case_schemas.py`, `auth.py`, `auth/rbac.py`, `auth/jwt.py`, `services/case_service.py`, `services/audit_service.py`, `api/errors.py`, `main.py` and `backend/alembic/versions/0001_initial_schema_rls.py`.

### Identity: `GET /api/v1/auth/me` (`backend/app/api/auth.py::me`)

- Exact response fields are pinned in `schemas/identity-me.response.schema.json`: `actor{sub, role}`, `tenant{id, slug, short_code, name}`, `capabilities` (all 11 booleans: `read_evidence`, `read_audit`, `escalate`, `approve_post`, `short_pay`, `request_credit_memo`, `edit_tenant_policy`, `reveal_redacted_span`, `run_simulator`, `run_evals`, `read_scorecard`) and `lock_reasons` (subset of the 7 action keys in `rbac.get_capabilities`).
- Before every tool call the server verifies the launcher bearer credential via `GET /api/v1/auth/me` (2s timeout, no shared cache), validates this schema, and requires **all** of: `actor.role == "auditor"`, `tenant.id == RECONCILEOS_MCP_TENANT_ID`, and the tool capability (`read_evidence` for list/summary, `read_audit` for audit). Absent, malformed, non-auditor or mismatched identity fails closed. Identity deadline exceeded maps to `UPSTREAM_TIMEOUT`; identity 429/5xx/transport failure maps to `UPSTREAM_UNAVAILABLE`; 404/other non-200 maps to `ACCESS_DENIED`; 401 maps to `ACCESS_EXPIRED`.
- Credential source is the protected launcher only: `RECONCILEOS_API_BASE_URL`, `RECONCILEOS_MCP_ACCESS_TOKEN` (secret; never a tool argument, stdout, error or log), `RECONCILEOS_MCP_TENANT_ID` (canonical lowercase UUID), and optional `RECONCILEOS_MCP_AUDIT_ENABLED` (enabled only when exactly `true`; absent/other = disabled). No client-selected tenant or role.
- **`/auth/me` registered-tenant dependency (not demo-only):** `me()` calls `get_demo_tenants()`, whose pinned migration SQL (`backend/alembic/versions/0001_initial_schema_rls.py`) is `SELECT t.id, t.slug, t.short_code, t.name FROM public.tenants AS t ORDER BY t.slug`. Despite the function name it reads **all registered tenants**, not only `_DEMO_SLUGS`. `/auth/me` is **not** blocked by `demo_mode` or `DemoGateMiddleware` (only `/auth/demo-directory`, `/auth/demo-token`, `/simulator/run` and POST `/evals/run` are gated), and `demo_mode` only changes `run_simulator`/`run_evals` capability locks. Therefore a registered non-demo tenant passes `/auth/me`; `/auth/me` returns 404 only when the credential tenant is absent from `public.tenants`, mapped by MCP to `ACCESS_DENIED`. Non-demo and absent-tenant behavior is covered by fixtures/scenarios; no backend change is part of Wave 1B.
- **Auditor vs `read_audit`:** `rbac.get_capabilities` returns `read_audit: true` for every role, so `read_audit` cannot establish auditor identity. The MCP gate requires `actor.role == "auditor"` from the verified `/me` response independently.
- JWT claims (`iss`, `aud`, `exp`, `iat`, `sub`, `tenant_id`, `role`, `demo_session`, HS256) are verified by the backend `decode_token`; expired/invalid tokens surface as 401, mapped by MCP to `ACCESS_EXPIRED`.

### `list_cases` -> `GET /api/v1/cases` (`read_cases` / `case_service.list_cases`)

- Input allowlist (`schemas/list-cases.input.schema.json`, `additionalProperties:false`): `status` (unique subset of `CaseStatus`: `HITL_PAUSED`, `AUTO_APPROVED`, `APPROVED_POSTED`, `POLICY_BLOCKED`, `ESCALATED`, `RESOLVED_SHORT_PAY`, `RESOLVED_CREDIT_MEMO`), `currency` (`^[A-Z]{3}$`), `page` (1..200), `page_size` (1..20). Defaults follow backend `page=1`, `page_size=20`.
- Backend permits `page_size` 1..50; the contract cap is **20** so output stays bounded. Backend-only filters `min_variance`, `max_variance`, `sla_filter`, `injection_only`, `sort` are intentionally not exposed.
- Output (`schemas/list-cases.output.schema.json`): `page`, `total`, `items[]` (max 20) with exactly `case_id` (from `CaseSummaryResponse.id`), `status`, `currency`, `invoice_total`, `matched_payable_total`, `variance_amount`. All amounts remain decimal strings (no JSON floats). Excluded: tenant/tenant_id/tenant_short_code/actor_role/page_size/capabilities, `external_invoice_id`, `vendor_name`, `po_number`, `variance_pct`, `variance_basis`, `pause_reason`, policy/checkpoint versions, `sla_deadline_at`, `approvals_received`, `required_approvals`, `injection_status`, `erp_posting_id`, `synthetic_demo_data`, `llm_provider`, `llm_proposal`, timestamps.

### `get_case_summary` -> `GET /api/v1/cases/{case_id}` (`read_case_detail` / `get_case_detail`)

- Input (`schemas/get-case-summary.input.schema.json`): only `case_id`, canonical lowercase hyphenated UUID. Rejects malformed IDs, traversal text, uppercase UUID forms, extra arguments (`tenant_id`, `role`, `action`).
- Output (`schemas/get-case-summary.output.schema.json`): only `status`, `currency`, `matched_payable_total` (from `CaseSummaryResponse`); `line_differences[]` from `LedgerLineResponse` with `line_id`, `evidence_status`, `verdict`, `amount_delta`, `received_qty_delta`, `unit_price_pct_delta`, `linked_clause_id` (max 200); and `citation_identifiers[]` from `ContractCitationResponse` with **only** `clause_id` and `page_number` (max 50). Free-text `section` is stripped throughout (schema rejects it, projection drops it, synthetic sentinel fixture proves non-leakage). Amounts remain decimal strings.
- Excluded as untrusted document content or unnecessary authority data: `dispute_email` (`body_text`, `subject`, `sender`, `sanitized_excerpt`, `full_plain_text_redacted`), `quoted_span`, line `description`/`sku`/`unit`/quantities, `provider_input_scan`, `timeline_events`/reasons/interrupt payloads, `allowed_actions`, `lock_reasons`, `approvals_received`, `llm_proposal`, `contract_title`, `char_start`/`char_end`, `similarity_score`, `retrieved_at`, `tenant_id`, `actor_role`.

### `get_audit_summary` -> `GET /api/v1/cases/{case_id}/audit` (`read_case_audit` / `get_case_audit`)

- **Disabled by default.** Requires **all** gates: deployment opt-in `RECONCILEOS_MCP_AUDIT_ENABLED=true`, verified tenant-bound `actor.role == "auditor"`, verified global `capabilities.read_audit == true`, **and** before any audit GET a case detail GET `/api/v1/cases/{case_id}` whose `tenant_id` matches the verified identity tenant, `case_summary.id` matches the requested `case_id`, and `allowed_actions.read_audit === true`. Before parsing the pre-audit case detail JSON, a declared `response_bytes` above the 262144-byte read cap fails with `OUTPUT_LIMIT_EXCEEDED`; the actual body-size check is retained after parsing. Absent, mismatched, malformed or false case-specific authorization fails closed with `ACCESS_DENIED` without calling the audit endpoint.
- Input (`schemas/get-audit-summary.input.schema.json`): only `case_id` UUID.
- Output (`schemas/get-audit-summary.output.schema.json`): first 20 events in backend `seq_id` order as `{events:[{event_kind, occurred_at}], truncated}` mapping `AuditEventResponse.action` -> `event_kind` and `created_at` -> `occurred_at`. Excluded raw records: `seq_id`, `event_id`, `tenant_id`, `case_id`, `actor_sub`, `actor_role`, `reason`, `before_state`, `after_state`, `policy_version`, `checkpoint_ref`, `idempotency_key`, `erp_posting_id`, `prev_hash`, `event_hash`, and every `idempotency_records` field (`request_hash`, `response_json`, etc.).

## Inputs, outputs, limits and errors

- Strict schemas: JSON Schema draft 2020-12 under `schemas/`; every object node sets `additionalProperties:false` (audited by the validator). No unexpected tool arguments; unknown tools (including approval, simulation, policy update, ERP or generic HTTP proxy) are rejected with `INVALID_ARGUMENTS`.
- Authoritative backend: FastAPI remains source of truth. Only fixed GET mappings above exist; no write tools, no retry of writes, no HTTP proxy, no database credentials, no client-selected tenant/role. Each session is one process, no shared cache. `get_case_summary`/`list_cases` still do not expose mutation authority.
- Bounds: `list_cases` output <= 20 items and <= 16384 UTF-8 bytes; `get_case_summary` <= 200 lines, <= 50 citations, <= 32768 bytes; `get_audit_summary` <= 20 events, <= 16384 bytes; any upstream response read cap <= 262144 bytes. Byte bounds are compact UTF-8 JSON (`separators=(",",":")`).
- Deadlines: identity `/auth/me` 2s, upstream GET 5s, whole tool call 8s. Cancellation propagates to the in-flight request and returns `CANCELLED`; no retries.
- Safe typed errors (`schemas/error.schema.json`): exactly `{error_code, message, correlation_id}`; fixed messages in `contract.json.errors`, no `detail`, raw upstream body, token, args echo or stack trace. Correlation IDs match `^[A-Za-z0-9._-]{1,128}$` (backend `CorrelationMiddleware`), kept in redacted diagnostics alongside error code/tool name only.

| Condition | Error code |
| --- | --- |
| Missing/malformed credential, non-auditor role, tenant mismatch, `/auth/me` 404 or invalid identity body, missing capability, audit opt-in disabled, audit case-detail absent/mismatch/`allowed_actions.read_audit != true`, upstream 403 | `ACCESS_DENIED` |
| Expired credential, `/auth/me` 401, upstream 401 between calls | `ACCESS_EXPIRED` |
| Unknown tool, malformed/extra arguments, pagination/filter bounds, non-object args | `INVALID_ARGUMENTS` |
| Upstream 404 (including cross-tenant RLS miss) | `CASE_NOT_FOUND` |
| Identity or upstream deadline exceeded | `UPSTREAM_TIMEOUT` |
| Identity or upstream 5xx/429/transport failure | `UPSTREAM_UNAVAILABLE` |
| Upstream 200 missing/wrong consumed fields or invalid minimized values, item count > page_size/20 | `INVALID_UPSTREAM_RESPONSE` |
| Upstream read > 262144 bytes or minimized output > tool byte bound | `OUTPUT_LIMIT_EXCEEDED` |
| Caller cancellation | `CANCELLED` |

## Fixtures and validation evidence

- `fixtures/identity/`: synthetic `/auth/me` responses for demo tenants, a registered non-demo tenant (`globex-manufacturing`), three non-auditor roles, capability drift (`read_audit:false`, `read_evidence:false`), and a malformed missing-field identity.
- `fixtures/upstream/`: synthetic `/cases` (all three tenants, paged, 21-item overflow), `/cases/{id}` (with emails, quoted injection text, notes, timeline), missing-field detail, malformed-JSON detail, citation-section sentinel detail, case-detail audit-authorization variants (`read_audit:false`, missing `allowed_actions`, missing `read_audit`, case mismatch, tenant mismatch), and `/audit` raw records (2-event and 23-event truncation). All values are synthetic; no real invoices, secrets or tokens.
- `fixtures/inputs/`, `fixtures/outputs/`, `fixtures/outputs-negative/`, `fixtures/catalog.json`: positive and negative schema fixtures (including rejection of a citation `section` field), decimal-string preservation, byte/item bounds and forbidden-key checks.
- `fixtures/scenarios.json`: allowed list/summary/section-sentinel/non-demo-tenant/audit/truncation and denied cases covering absent/expired/disallowed identity, identity timeout/unavailable typed errors, mismatch, tenants (`CASE_NOT_FOUND`), audit opt-out default, global read_audit/read_evidence denial, case-specific audit authorization absent/mismatch/denied before audit GET, oversize declared case-detail malformed JSON gated before parsing, within-limit malformed case-detail JSON failing as `INVALID_UPSTREAM_RESPONSE`, absent registered tenant 404, malformed IDs, unexpected args, pagination, missing fields, oversize upstream/output, timeout, cancellation, unknown write tool and generic proxy.
- Fixture-only projections in `validate_contract.py` verify minimized outputs mirror the mapping and redact forbidden keys; this is test tooling, not the Wave 2B runtime.

## Limitations / open items for Wave 2B

- No MCP runtime, package manifest, SDK version pin or package test command is added here; Wave 2B must choose and pin the official SDK/version and exact package test command before implementation. Contract fixtures only model HTTP JSON shape; network/TLS transport and real local API under forced RLS are deferred.
- `/auth/me` still requires the credential tenant row to exist in `public.tenants` because `get_demo_tenants()` SQL reads all registered tenants; it is not demo-slug restricted, and no backend directory change is needed for registered non-demo tenants.
- `read_audit` is shared by all roles in v1; auditor identity is enforced only by MCP reading `actor.role` from verified `/me`, while `get_audit_summary` also enforces case-specific `allowed_actions.read_audit` via a pre-audit case detail GET.
- Audit output returns only first 20 event kinds/times (`truncated=true` when more exist) with no audit pagination; cross-tenant case IDs are indistinguishable from absent ones (`CASE_NOT_FOUND`). `list_cases` deliberately rejects backend-valid `page_size` 21..50 and does not expose variance/SLA/sort filters. No remote transport or production-readiness claim.
