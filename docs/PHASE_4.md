# Phase 4 · Finance operations and agent access

**Proposal, baseline `19f8998`.** Preserve the working v1 demo and its API. The release has two independently reversible changes. Operators can explain and resolve a discrepancy from one workspace. An authenticated agent can read a bounded case summary without acquiring payment authority.

## Delivery sequence

Use isolated worktrees pinned to a recorded base SHA. Open a draft PR per independently releasable change. Assign one owner per shared file. Only the integrator updates shared wiring after the relevant lanes pass. Refresh dependent branches and rerun affected checks after integration.

| Wave / branch | Exclusive scope | Prerequisite and exit evidence |
| --- | --- | --- |
| 0 · `docs/phase-4-workbench-plan` | [Design contract](../DESIGN.md), this plan | Record baseline screenshots, test results, sizes and task timings before implementation. Track unmeasured values as unknown. |
| 1A · `exp/ledger-a`, `exp/ledger-b` | Separate copies of MatchLedger and local styles | One pinned v1 harness with identical fixtures, time budget, viewport set, props and citation callbacks. Score anonymously. Carry forward at most one implementation. |
| 1B · `feat/mcp-contract` | `mcp-server/contracts/` and synthetic fixtures | Pin the case API schema. Agree tool inputs, minimized outputs, timeout and error mapping. No runtime changes. |
| 1C · `test/assurance-baseline` | `tests/assurance/` | Inventory existing role, tenant, replay and eval checks. Record gaps and expected outcomes. Keep sensitive evidence private. |
| 2A · `feat/workbench-foundation` | Shell, index.css, shared visual primitives | After 1A, freeze semantic tokens, focus treatment and responsive ownership. Approve one rendered vertical slice. |
| 2B · `feat/mcp-readonly` | `mcp-server/src/`, package manifest and package tests | After 1B, prove initialization, listing, tool calls and denied states with an in-process test client. |
| 3A · `feat/queue-evidence` | QueuePanel, MatchLedger, EvidencePanel, local styles | After 2A, preserve line and clause navigation, amount accuracy and focus restoration. |
| 3B · `feat/decision-history` | ActionsAside, Timeline, Modal, local styles | After 2A, prove one submission, pending state, conflict, quarantine and outcome visibility. |
| 3C · `feat/policy-evals` | PolicyView and EvalsView, local styles | After 2A, prove read-only roles, failed loads, stale timestamps and empty results. |
| 4 · `feat/phase-4-integration` | WorkbenchView, App, deployment examples, user docs, cross-lane tests | Integrate serially, repeat task trials and verify rollback. Release UI and MCP separately. |

Maximum three active workers. Start 1A twice plus 1B, then start 1C when a slot clears. A blocked UI comparison must not prevent 1B or 1C. Keep databases, Compose project names, ports and synthetic tenants isolated. Never share a writable database across competing trials.

## Operator trials

Score only the analyst ledger and citation task in both variants and v1 with the same seeded data and role. The approver, auditor and tenant-switch tasks are full-workbench integration gates outside the comparison. Capture time to correct answer, incorrect actions, keyboard stops, overflow, build size, implementation time and rework. Record participant count and distinguish scripted checks from human trials.

- Analyst identifies the missing quantity, variance and supported amount, follows the cited evidence and returns without losing the queue.
- Finance approver confirms a permitted short-pay once, then finds the receipt after reload. Repeat with a stale version and an unresolved ERP outcome.
- Auditor traces a decision without write controls. A quarantined message remains separate from the payable case. Switching tenants during loading displays no previous data.

Reject either variant for wrong math, unauthorized actions, lost decision identity, cross-tenant display, keyboard traps or blocked task completion. Score remaining variants out of 100. Allocate 30 to variance and matched-amount clarity, 25 to evidence navigation, 20 to accessibility, 15 to responsive density and 10 to maintainability. Require 85 and no critical regression. Within five points prefer less rework and fewer dependencies. Keep v1 if neither qualifies. One trial informs this component only.

## MCP server contract

Start with an optional local stdio process using the official SDK. Keep FastAPI authoritative. No database credentials, client-selected tenant or role, generic HTTP proxy, approval, simulation, policy update or ERP tools. The initial deployment is one process per authorized user with a dedicated, short-lived, tenant-bound auditor credential for the configured backend. Load it via a protected launcher, never tool arguments. Verify identity through the configured backend before tool access. Fail closed on absent, expired, mismatched or non-auditor identity. Test that FastAPI denies business mutations with the same credential. Reserve stdout for protocol messages.

| Proposed tool | Existing GET under `/api/v1` | Output allowlist |
| --- | --- | --- |
| `list_cases` | `/cases` | Validated status, currency and pagination filters. Return page, total and up to 20 case IDs, statuses and currency amounts. |
| `get_case_summary` | `/cases/{case_id}` | UUID input. Return case status, matched payable, currency, line differences and citation identifiers only. |
| `get_audit_summary` | `/cases/{case_id}/audit` | Disabled by default. Require explicit deployment opt-in, verified auditor identity and case read_audit permission. Test redaction and denial independently. Return bounded event kinds and times. Exclude raw records. |

Validate against `backend/app/api/case_schemas.py`. Preserve decimal strings. Treat document content as untrusted data. Exclude emails, free-text notes, raw audit payloads, request hashes and idempotency keys. Bound response bytes and deadlines. Do not retry writes. Reject unexpected arguments. Return safe typed errors for expired access, denied access, unavailable cases and upstream timeout. Keep correlation IDs in redacted diagnostics. No shared cache across sessions.

Start with synthetic contract tests for role restrictions, two tenants, malformed IDs, pagination, missing fields, cancellation and output redaction. Repeat with the real local API under forced RLS. Defer remote transport to a separate design review covering authorization, resource audience, consent and credential isolation. See [MCP security guidance](https://modelcontextprotocol.io/specification/latest/basic/security_best_practices).

The v1 read_audit capability is shared across roles. It cannot establish auditor identity on its own. Never inherit a finance bearer token.

## Release evidence and rollback

1. Reproduce the baseline from the same lockfiles and record SHA, environment, passed, failed and skipped counts. Run frontend typecheck and build, existing PostgreSQL-backed API, RLS, ERP and golden suites, Ruff, strict mypy, Compose validation and MCP contract checks where applicable. A skipped critical check is an open gate.
2. Capture the design matrix, keyboard and zoom results, synthetic tenant traces, zero false approvals on the golden set and no duplicate posting. Record bundle and latency changes against baseline. Include independent review, remaining risks, owner and rollback result in each release record.
3. Pilot with synthetic fixtures first. Require data-owner consent and retention limits before any real invoice trial. Stop on a wrong amount, data crossover, duplicate action or unexplained missing evidence. Restore the previous frontend artifact, stop the optional server and revoke its credentials independently. Verify v1 case lookup and audit after rollback. No schema migration is planned.
4. Keep defensive findings in a restricted register for triage. Publish only sanitized status and approved issue summaries after review. Log remediation separately. No production readiness claim until operational monitoring, backup restore, access review and rollback are demonstrated.
