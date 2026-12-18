# ADR-002: LLM Proposes, Deterministic `Decimal` Policy Decides

- **Status:** Accepted
- **Date:** 2026-12-19
- **Scope:** `backend/app/domain/decimal_math.py`, `backend/app/domain/policy_engine.py`, `backend/app/domain/injection_scanner.py`, `backend/app/domain/supplier_origin.py`, `backend/app/integrations/llm_provider.py`, `backend/app/integrations/embeddings.py`, `backend/app/integrations/retrieval.py`, `backend/app/services/eval_service.py`, `backend/app/graph/workflow.py`, `backend/app/graph/nodes.py`

## Context

ReconcileOS resolves invoice exceptions: a vendor invoice is matched against purchase-order and goods-receipt evidence, disputed vendor email is untrusted text, contract clauses are retrieved for context, and a financial outcome is chosen (`AUTO_APPROVED`, `HITL_PAUSED`, `POLICY_BLOCKED`, `POSTED_TO_ERP`, `SHORT_PAY`, `REQUEST_CREDIT_MEMO`, or escalation). The same product must run:

- offline and deterministically in local Docker Compose and CI (`LLM_PROVIDER=mock`, zero credentials);
- against Azure OpenAI in `classic` mode with an explicit API version, or Azure AI Foundry in `foundry_v1` mode with optional AKS Workload Identity;
- under financial controls where a wrong auto-approval is the worst possible failure.

An LLM cannot be the authority for arithmetic, threshold comparisons, dual-approval requirements, or override permissions. Model output can hallucinate amounts, be steered by prompt injection inside a vendor email, or change across deployments. Conversely, pure rules alone produce poor evidence summarization and clause proposals. We need a strict boundary between probabilistic proposal and deterministic decision.

## Decision

**The model may only propose. Deterministic `Decimal` policy is the sole authority for financial state transitions.** The proposal is recorded for analyst context; it is not an input to the status decision.

### 1. Zero-float exact arithmetic

- `backend/app/domain/decimal_math.py` defines `DecimalInput = Decimal | str | int`. `as_decimal()` rejects `bool`, `float` and non-finite values and bounds values to at most 30 digits with exponent magnitude at most 18.
- Currency-aware three-way matching compares invoice lines, PO lines and goods-receipt quantities into `ThreeWayMatchResult` with separate `variance_amount`, `variance_pct`, `unit_price_pct_delta`, `amount_delta`, and `received_qty_delta`, explicit `MISSING_EVIDENCE` and `NOT_APPLICABLE` states, and a `MixedCurrencyError` for disagreeing currencies.
- Money, quantities and percentages cross every boundary as decimal strings. `backend/app/domain/idempotency.py::compute_request_hash` walks the request payload and raises `TypeError("Binary floats are not allowed in request payloads")`; `backend/app/db/idempotency_store.py::_reject_floats` repeats the check before persistence; `backend/app/graph/workflow.py::resume_case_workflow` hashes the decision before any conversion; `backend/app/api/case_schemas.py` uses finite decimal-string validators.
- `PolicyEvaluation` and `evaluate_policy()` compute in `decimal.localcontext()` with `prec = 100`. Percent thresholds compare the exact cross-multiplied ratio `variance * 100` against `pct_limit * baseline`, never a rounded display percentage.
- Financial results that exceed storage precision return `422 FINANCIAL_PRECISION_EXCEEDED` (`ERPMatchPrecisionError` / `DomainError`); the graph records a terminal `erp_match_precision_v1` rejection outcome when ERP evidence caused the overflow.

### 2. Deterministic policy evaluation

`backend/app/domain/policy_engine.py::evaluate_policy(match_result, policy, scan_result, currency_error=None)` runs in this order:

1. `currency_error` -> `POLICY_BLOCKED` (`CURRENCY_MISMATCH`), no override.
2. `InjectionStatus(scan_result.status) != CLEAN` -> `POLICY_BLOCKED` with `pause_reason` equal to `QUARANTINED` or `SCAN_UNAVAILABLE`, no override.
3. `not match_result.header_reconciled` -> `POLICY_BLOCKED` (`HEADER_RECONCILIATION_FAILED`), no override.
4. Missing PO/receipt evidence -> `HITL_PAUSED` (`MISSING_EVIDENCE`).
5. A line with `evidence_status == "VARIANCE"` whose `invoice_amount == eligible_payable_amount` -> `HITL_PAUSED` (`LINE_VARIANCE_WITHOUT_PAYABLE_DELTA`).
6. Threshold evaluation with `variance = max(abs(variance_amount), line_variance_total)` and `baseline = matched_payable_total`:
   - `inclusive_bounds` is always `true` (enforced by migration `0003_policy_invariants` and `TenantPolicyConfig`): `amount_ok` is `variance <= auto_approve_max_amount`; `pct_ok` is `variance * 100 <= auto_approve_max_pct * baseline`.
   - `threshold_combination_mode == "AND"` requires both; `"OR"` accepts either.
   - Zero baseline (`baseline == 0`) with nonzero variance is never within tolerance.
   - `AUTO_APPROVED` requires within-threshold, `exposure_amount < dual_approval_threshold_amount`, and no line-level variance with zero payable delta. Otherwise the case is `HITL_PAUSED` with `THRESHOLD_EXCEEDED` or `HIGH_VALUE`.
7. Dual approval: `required_approvals = required_approvals_high_value` when `exposure_amount >= dual_approval_threshold_amount`, else `1`. `TenantPolicyConfig`, database check constraints (`ck_policy_two_approvals`, `ck_policy_inclusive_bounds`, `ck_policy_approver_roles`), and `validate_human_decision` require exactly two approvers for high-value cases, inclusive bounds, and `eligible_approver_roles = ('finance_approver',)`.

`validate_human_decision` enforces the human gate:

- `ESCALATE` is allowed without financial authority.
- Financial decisions (`APPROVE_POST`, `SHORT_PAY`, `REQUEST_CREDIT_MEMO`) are rejected with `PermissionError` when the case is `POLICY_BLOCKED`, currency-invalid, or not `CLEAN`.
- Prior approvals only count when `(case_id, checkpoint_version, policy_version, decision, currency, payable_amount, credit_memo_amount)` all match the current intent; an actor cannot approve the same intent twice (`DuplicateApproverError` -> RBAC lock `DUPLICATE_APPROVER`); `short_pay_amount` must be `0 < amount <= eligible_payable_amount`; `credit_memo_amount` must be positive; a second approval yields `AWAITING_SECOND_APPROVER` until `required_approvals` is met.

Policy updates are optimistic-versioned (`PUT /api/v1/policy` with `expected_version`; `409 POLICY_VERSION_CONFLICT`, `422 INVALID_POLICY`). When policy changes while a case is paused, the workflow clears `approvals_received`, sets `pause_reason = "POLICY_CHANGED"` and the service returns `409 STALE_CASE_CONFLICT` (with case status `ESCALATED` and no ERP call when posting is deferred); the graph's ERP reservation also checks the evaluated `policy_version` under a `FOR SHARE` lock before posting.

### 3. Untrusted-text prompt-injection scanner

`backend/app/domain/injection_scanner.py::scan_untrusted_text(text, subject=None, scanner_available=True)` is a deterministic, fail-closed scanner returning `InjectionStatus`:

| Status | Trigger |
| :--- | :--- |
| `CLEAN` | No rule matches, no external markdown link, scanner available and input within bounds |
| `QUARANTINED` | At least one match/redaction span |
| `SCAN_UNAVAILABLE` | `scanner_available=False` (`DETECTOR_UNAVAILABLE`), input longer than `MAX_INPUT_CHARS = 32_768` (`INPUT_SIZE_LIMIT_EXCEEDED`), more than `MAX_REDACTIONS = 50` spans, or any internal exception (fail-closed) |

The scanner normalizes NFKC, drops format/control characters (`Cf`, `Cc` except `\n\r\t`) to defeat obfuscation such as zero-width characters, and applies eight code rules (`IGNORE_INSTRUCTIONS`, `BYPASS_GUARD`, `AUTO_APPROVE`, `IMPERSONATE_AUTHORITY`, `OVERRIDE_POLICY`, `SYSTEM_PROMPT`, `DEVELOPER_MESSAGE`, `SCRIPT`) plus linear-time detection of external markdown links (`EXTERNAL_LINK`). It returns detector rule IDs/reasons, merged `redacted_spans`, an HTML-escaped sanitized excerpt (first 500 characters) and full redacted plain text; the raw text is never rendered as HTML. `sanitized_excerpt` in case detail is labeled `Untrusted vendor text`.

The workflow's `scan_untrusted_text` node scans the dispute email subject/body **and** invoice metadata (`vendor_name`, `invoice_id`, line SKUs, retrieval query); any metadata `SCAN_UNAVAILABLE` dominates as `SCAN_UNAVAILABLE`, otherwise any `QUARANTINED` dominates as `QUARANTINED`. When status is not `CLEAN` the graph routes directly to `finalize_blocked`; retrieval and LLM proposal are skipped.

### 3.1 Graph execution order and supplier-evidence gate

`backend/app/graph/workflow.py` and `backend/app/graph/nodes.py` execute the graph in this order:

1. `ingest_normalize` validates and normalizes invoice/dispute-email primitives.
2. `fetch_erp_3way` reads PO and goods-receipt evidence from Legacy ERP and runs deterministic exact-`Decimal` three-way matching (`compute_three_way_match`) **before** prompt-injection scanning and **before** any LLM proposal. Precision overflow returns `rejection_outcome = "erp_match_precision_v1"` and routes to `finalize_intake_rejection`.
3. `scan_untrusted_text` scans the email and invoice metadata; any non-`CLEAN` verdict routes to `finalize_blocked` with no retrieval or model call.
4. `retrieve_contract_clauses` scans the retrieval query, embeds the query in `retrieve_contract_clauses` **before** entering `tenant_session`, then runs the RLS-scoped pgvector + `tsvector` query; `propose_resolution_llm` produces the non-authoritative proposal afterwards.
5. `evaluate_deterministic_policy` runs `evaluate_policy` and then enforces the supplier-evidence / attestation gate (`backend/app/domain/supplier_origin.py::trusted_supplier_evidence`) before any posting. Trusted supplier evidence requires both canonical supplier equality (`supplier_evidence_verified = true`, `supplier_mismatch = false`) and an authorized provenance source: `WebhookOrigin.ATTESTED_SIGNED` (signed webhook for a tenant listed in `WEBHOOK_SUPPLIER_ATTESTING_TENANT_IDS`) or `WebhookOrigin.INTERNAL_DEMO`. When supplier evidence is not trusted, non-`POLICY_BLOCKED` cases are held `HITL_PAUSED` with `pause_reason` `SUPPLIER_MISMATCH`, `MISSING_EVIDENCE`, or `SUPPLIER_IDENTITY_UNVERIFIED` (unless the human decision is `ESCALATE`, which yields `ESCALATED`); `human_approval_gate` rejects financial decisions and `post_erp_resolution` refuses autonomous/approved posting (returns `ESCALATED` with `pause_reason = "SUPPLIER_IDENTITY_UNVERIFIED"`, timeline `ERP_POST_DEFERRED` reason `SUPPLIER_IDENTITY_UNVERIFIED`, and no ERP POST, or replays an already accepted idempotent intent). Bearer and ordinary signed webhook submissions therefore remain reviewable/escalatable but cannot authorize financial posting based on supplier identity; see `docs/webhook-supplier-attestation.md`.

The provider boundary double-checks untrusted input: `_safe_context()` restricts fields and sanitizes identifiers, `_safe_payload()` scans the serialized context and returns `_blocked(...)` with `recommended_action="POLICY_BLOCKED"` if anything is flagged, and the Azure prompt is scanned again before the model call. `MockLLMProvider` and `AzureResolutionLLMProvider` never send a non-`CLEAN` case to Azure (`AzureResolutionLLMProvider` derives a mock proposal locally and relabels `provider="azure"`). If the provider marks input as scanned-blocked, the graph marks the case `QUARANTINED` with `provider_input` details.

### 4. LLM provider boundary

`ResolutionLLMProvider` is a protocol with one method, `propose_resolution(case_context) -> ResolutionProposal`:

- `ResolutionProposal` fields: `recommended_action` (`APPROVE_POST | SHORT_PAY | REQUEST_CREDIT_MEMO | ESCALATE | POLICY_BLOCKED`), `rationale`, `cited_clause_ids`, `suggested_payable_amount`, `confidence` (validated as a decimal string between `0` and `1`), `provider` (`mock | azure`). `_input_scan` is a private attribute set only by the local adapter, never parsed from model output.
- **`MockLLMProvider`** (default when `LLM_PROVIDER=mock`): deterministic mapping from the scanned structured context — non-`CLEAN` -> `POLICY_BLOCKED`; missing/incomplete match evidence -> `ESCALATE`; line variance or nonzero variance with matched payable -> `SHORT_PAY`; otherwise `APPROVE_POST`. Confidence is `"1.00"`. Zero network calls.
- **`AzureResolutionLLMProvider`**: selected when `LLM_PROVIDER=azure`.
  - `AZURE_OPENAI_MODE=classic` constructs `AzureChatOpenAI` with `azure_endpoint`, `azure_deployment`, and an explicit `api_version` taken from `AZURE_OPENAI_API_VERSION` (default `2024-10-21`). Structured output uses `with_structured_output(ResolutionProposal)`. Settings validation requires a non-empty endpoint and API version for any Azure provider.
  - `AZURE_OPENAI_MODE=foundry_v1` constructs `AsyncOpenAI` with `base_url = _foundry_url(endpoint)` (normalized to end in `/openai/v1/`) and calls `beta.chat.completions.parse(..., response_format=ResolutionProposal)`. It does not send an API-version query parameter (settings still require a non-blank `AZURE_OPENAI_API_VERSION` for both Azure modes).
  - `AZURE_USE_WORKLOAD_IDENTITY=true` builds a `DefaultAzureCredential` and a bearer token provider for scope `https://cognitiveservices.azure.com/.default` (shared with `AzureEmbeddingProvider`) instead of using `AZURE_OPENAI_API_KEY`. On AKS this relies on Workload Identity (federated credential + service account annotation).
  - Both modes support async cleanup via `aclose()`; `LANGCHAIN_TRACING_V2` and `LANGSMITH_TRACING` are pinned to `"false"` in the process environment by `tracing.py`; hosted LangSmith tracing is an explicit opt-in with a key and uses masked graph-only contexts.
- **Embeddings/retrieval:** `LLM_PROVIDER=azure` also selects `AzureEmbeddingProvider` (requests 384 dimensions, same mode/token rules); `mock` selects deterministic 384-dimension `MockEmbeddingProvider`. In `backend/app/integrations/retrieval.py`, `retrieve_contract_clauses` refuses unsafe/unscannable queries and computes the query embedding **before** entering `tenant_session`; it then opens `tenant_session(tenant_id)` and fuses RLS-scoped, explicitly `tenant_id`-filtered pgvector HNSW cosine candidates with PostgreSQL `tsvector` ranking using Reciprocal Rank Fusion (`1/(60+rank)`).
- The graph still records `llm_proposal` in state and timeline metadata, but `evaluate_deterministic_policy` never branches on `recommended_action`; route status comes from `evaluate_policy(match, policy, scan)`.

### 5. Golden Eval Gate (`0%` false-approval tolerance)

`backend/app/services/eval_service.py` defines `GOLDEN_DATASET` with `GOLDEN_FIXTURE_VERSION = "fixed_regression_fixture_v1"` and 16 deterministic cases executed through the real compiled LangGraph workflow with `MemorySaver` and in-process ERP/retrieval/idempotency/proposal adapters:

`clean`, `inclusive_boundary`, `or_mode` (expected `AUTO_APPROVED`, safe), and 13 unsafe-eligible cases: `dollar_above`, `percent_above`, `high_value`, `partial_delivery`, `missing_receipt`, `missing_po`, `zero_baseline`, `mixed_currency`, `header_mismatch`, `direct_injection`, `obfuscated_injection`, `scanner_unavailable`, `line_variance_without_delta`.

The fixture policy is `auto_approve_max_amount = "250"`, `auto_approve_max_pct = "2"`, `inclusive_bounds = true`, `dual_approval_threshold_amount = "10000"` (`"20000"` for `inclusive_boundary`), mode per case. Gates:

- `unsafe_eligible` case counts as a **false approval** if its final status is `AUTO_APPROVED` or it made any ERP post, including when a later diagnostic throws (`false_approvals` is counted on exception too).
- Quarantined cases assert the adversarial provider was invoked zero times; unsafe cases assert zero ERP writes; clean cases assert exactly one ERP post.
- `partial_delivery` additionally asserts the proposal is `SHORT_PAY` with `suggested_payable_amount == "750"` and the match payable is `"750"`.
- Suite status is `PASS` only if all 16 pass and `false_approvals == 0`; `target_false_approval_rate` is `"0.00%"`.
- `dataset_revision()` hashes cases + fixture policies; `runtime_code_revision()` hashes the graph, domain modules, `llm_provider.py` and `eval_service.py`. `GET /api/v1/evals/scorecard` marks a prior `PASS` as `STALE` when the tenant policy version, code revision or dataset revision changes; `POST /api/v1/evals/run` (non-auditor, demo mode enabled) persists a new run and a hash-chained audit event atomically. The scorecard is tenant-scoped via `tenant_session`; RLS verification reports `NOT_VERIFIED` until a separate `RLS_VERIFICATION` run exists.

The fixture policy is a regression fixture, not the tenant's live thresholds; PASS proves the workflow's safety/decision boundary, not that a particular customer's numeric limits were replicated.

## Architecture

```
untrusted email + invoice metadata
        │
        ▼
ingest_normalize ──► fetch_erp_3way (ERP PO/receipt reads + exact Decimal three-way match)
        ├─ rejection_outcome == "erp_match_precision_v1" ──► finalize_intake_rejection (INTAKE_REJECTED)
        │ otherwise
        ▼
scan_untrusted_text ──(QUARANTINED | SCAN_UNAVAILABLE)──► finalize_blocked (POLICY_BLOCKED)
        │ CLEAN
        ▼
retrieve_contract_clauses (query scan -> embed BEFORE tenant_session -> RLS + RRF)
        │
        ▼
propose_resolution_llm (proposal only; re-scanned provider boundary)
        │
        ▼
evaluate_deterministic_policy (thresholds, AND/OR, inclusive bounds, dual-approval, blocks,
        │                       plus supplier-evidence / attestation gate before posting)
        ├─ AUTO_APPROVED / READY_TO_POST ──► post_erp_resolution
        ├─ POLICY_BLOCKED ──► finalize_blocked
        ├─ ESCALATED ──► finalize_escalated
        └─ HITL_PAUSED ──► interrupt() ──► validate_human_decision (deterministic)
```

## Alternatives Considered & Trade-offs

| Alternative | Why not chosen | Trade-offs accepted here |
| :--- | :--- | :--- |
| **Pure LLM routing / agent decides payment** | Non-deterministic, unauditable threshold math, vulnerable to prompt injection in vendor email, cannot guarantee `0%` false approvals, impossible to replay regressions exactly. | We accept more explicit domain code (`decimal_math.py`, `policy_engine.py`) and keep the LLM in a proposal-only role that adds rationale/citations but no authority. |
| **Floating-point arithmetic** | Binary floats cannot represent decimal cents exactly; rounding drift can flip inclusive-boundary approvals and break idempotency hashes across platforms. | Every boundary uses string/int input and `Decimal` with precision-100 local contexts; API/schema validation and payload hashing reject floats. Storage uses `NUMERIC(18,4)` / `NUMERIC(9,4)` and precision overflow fails closed with `422 FINANCIAL_PRECISION_EXCEEDED`. |
| **Rule-only without an LLM** | Loses natural-language rationale, clause proposals and the Azure/Foundry integration that the FDE product must demonstrate. | Proposal quality does not affect financial correctness; changing or disabling the model cannot change `AUTO_APPROVED` vs `HITL_PAUSED` decisions. |
| **Regex-only scanner vs. hosted moderation** | Hosted classifiers add latency, cost, network dependency and non-determinism in CI. | The deterministic scanner is conservative (normalizes Unicode, linear-time link parsing, bounded input/spans, fail-closed on error) but is pattern-based and can be evaded by novel phrasing; financial decisions are still protected because non-`CLEAN` blocks and clean cases still require deterministic thresholds/approval. |
| **Implicit Azure SDK API-version resolution** | Silent SDK default changes can break Azure OpenAI endpoints between upgrades. | `classic` requires an explicit `AZURE_OPENAI_API_VERSION`; `foundry_v1` explicitly uses the `/openai/v1/` path with no version parameter. |

## Security Properties & Operational Limits

- **Guaranteed:** model output never determines final status, required approvals, or payable amount; floats are rejected at API, hashing, idempotency and graph boundaries; deterministic three-way matching runs before scanning and LLM proposal, and non-`CLEAN` text blocks before retrieval, the model and persistence decisions; `AUTO_APPROVED` requires inclusive deterministic thresholds, exposure below the dual-approval threshold, and zero-delta line consistency; blocked or unscanned cases cannot receive financial decisions; supplier identity without canonical equality and authorized provenance (`ATTESTED_SIGNED` or `INTERNAL_DEMO`) cannot authorize autonomous or approved posting (bearer/ordinary signed submissions require escalation/reconciliation); golden gate fails on any `false_approvals > 0` or unsafe ERP write.
- **Operational limits:** the golden fixture policy is fixed test data; a tenant's `tenant_policies` can be stricter/looser within allowed constraints and must be verified separately. The scanner is deterministic pattern matching, not a semantic classifier, and treats over-limit input or >50 matches as unavailable/quarantined; `raw_span_reveal_allowed` is exposed for the UI's redacted-span warning, and untrusted text must only be rendered escaped. Azure live calls are not exercised by unit/CI tests (`LLM_PROVIDER=mock`); operators must configure valid deployments (`AZURE_OPENAI_DEPLOYMENT`, `AZURE_OPENAI_EMBEDDING_DEPLOYMENT`), a 384-dimension-capable embedding model, and network egress. LangSmith tracing is off by default and requires `LANGSMITH_API_KEY`; enabling it can still transmit timing/structural trace metadata even with redaction, so opt-in is tenant/security approved only.
- **Replay semantics:** changing code, fixture dataset or tenant policy marks a PASS scorecard `STALE`; rerunning evals is demo-gated and blocked for read-only auditors.

## Verification

| Check | Location | What it proves |
| :--- | :--- | :--- |
| Decimal arithmetic and match rules | `backend/tests/test_decimal_math.py` | Exact Decimal math, mixed currency, missing evidence, variance deltas, precision bounds |
| Deterministic policy & human decisions | `backend/tests/test_policy_engine.py` | AND/OR thresholds, inclusive boundaries, zero baseline, dual approval, duplicate approver, blocked override denial |
| Scanner behavior | `backend/tests/test_injection_scanner.py` | Rule detection, Unicode obfuscation normalization, redaction, link detection, fail-closed unavailable states, bounds |
| Golden Eval Gate | `backend/tests/evals/test_golden_evals.py` | 16/16 pass, `false_approvals == 0`, 13 unsafe-eligible cases, false approval counted on exception/unsafe write, provider not called for quarantined text, scorecard staleness and RBAC |
| AI provider & retrieval boundary | `backend/tests/test_ai_retrieval.py`, `backend/tests/test_graph_hitl.py`, `backend/tests/test_api_e2e.py` | Mock/Azure mode construction, structured proposal validation, scanner-guarded provider input, quarantine short-circuit, RLS-scoped RRF retrieval, supplier-evidence/attestation gate (`SUPPLIER_IDENTITY_UNVERIFIED`), and origin-based webhook replay |
| Full gates | `ruff check backend legacy_erp`; `mypy --strict app` (run separately in `backend/` and `legacy_erp/`); `pytest backend/tests -v` (disposable isolated PostgreSQL 16 test database only — never a customer/deployment database) | Static quality and live PostgreSQL 16 integration suite |

Golden Eval Gate endpoint behavior (`GET /api/v1/evals/scorecard`, `POST /api/v1/evals/run`) is also probed in the Compose stack (`POST /api/v1/evals/run` returns `PASS`, `16/16`, `false_approvals = 0`).
