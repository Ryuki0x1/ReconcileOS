# ADR-003: Stateful LangGraph HITL with Durable Idempotency and ERP Intent Boundaries

- **Status:** Accepted
- **Date:** 2026-12-19
- **Scope:** `backend/app/graph/` (`state.py`, `nodes.py`, `workflow.py`), `backend/app/db/checkpoint.py`, `backend/app/db/idempotency_store.py`, `backend/app/domain/idempotency.py`, `backend/app/domain/supplier_origin.py`, `backend/app/services/case_service.py`, `backend/app/services/precision_admission.py`, `backend/alembic/versions/` (revisions `0001_initial_schema_rls` through `0007_protocol_installation`)

## Context

Invoice exception resolution is a long-running, human-in-the-loop workflow. A case can pause for a finance approver, wait for a second approver on high-value invoices, or crash while an ERP posting is in flight. The backend must:

- pause and resume per case without holding an HTTP request or database connection open;
- persist workflow state across browser refreshes, pod restarts and rollouts, while rejecting tampered/unsafe deserialization;
- guarantee that duplicate webhooks, duplicate decision retries, concurrent approvers and retried ERP calls never double-post to the Legacy ERP;
- survive an ambiguous ERP timeout without silently assuming success or failure;
- evolve its write protocol safely through Alembic migrations.

The Legacy ERP exposes non-transactional HTTP endpoints with a `503` fault mode, schema drift (`v1` vs `v2`), and idempotent `POST /erp/v1/invoices/{invoice_id}/post-resolution` keyed by `X-Idempotency-Key`, plus a service-authenticated `GET /erp/v1/invoices/{invoice_id}/posting-receipt` that returns the persisted posting ID and SHA-256 `payload_hash`.

## Decision

Use LangGraph's stateful graph with PostgreSQL checkpointing and explicit HITL interrupts, layered with a database-enforced idempotency ledger and migration-owned ERP intent ownership. Workflow state is checkpoints; financial authority and deduplication are relational state.

### 1. Checkpointer in isolated `langgraph_cp` schema with strict msgpack

- `backend/app/db/checkpoint.py::checkpoint_saver()` connects as `reconcileos_checkpoint` using a dedicated `psycopg.AsyncConnection` (`autocommit=True`, `prepare_threshold=0`, `row_factory=dict_row`) with `SET search_path TO langgraph_cp, pg_catalog`, and wraps LangGraph's `AsyncPostgresSaver`.
- Strict deserialization is mandatory: `Settings.langgraph_strict_msgpack` defaults to `True`; `checkpoint_saver()` raises `ValueError("strict checkpoint deserialization is required")` if the setting is false, exports `LANGGRAPH_STRICT_MSGPACK=true`, and constructs `JsonPlusSerializer(allowed_msgpack_modules=None)` so checkpoint payloads cannot load arbitrary Python objects.
- `GraphDependencies` injects the ERP adapter, contract retriever, proposal provider, policy loader and `DatabaseIdempotency` (or test doubles). `ReconciliationState` stores only primitives; `nodes.primitive()` converts `Decimal`/`UUID`/datetimes into strings/ISO timestamps and `run_case_workflow` rejects non-primitive inputs before the initial checkpoint is written. Financial floats are rejected before graph input or resume (`compute_request_hash`).
- Thread identity is `tenant:{tenant_uuid}:case:{case_uuid}` (`make_thread_id`). Callers must authenticate the JWT principal and resolve tenant/case ownership before invoking `run_case_workflow`, `resume_case_workflow` or `aget_state`; the thread ID alone is not authorization.
- Checkpoints are schema-isolated from business tables (see ADR-001), and every runtime checkpoint connection runs `verify_checkpoint_role_privileges`; `/readyz` runs `verify_checkpoint_storage_ready`.

### 2. HITL graph, `interrupt()` and `Command(resume=...)`

The compiled graph (`backend/app/graph/workflow.py`) has these nodes and routes:

```
START -> ingest_normalize -> fetch_erp_3way
  ├─ rejection_outcome == "erp_match_precision_v1" -> finalize_intake_rejection -> END
  └─ continue -> scan_untrusted_text
        ├─ non-CLEAN -> finalize_blocked -> END
        └─ CLEAN -> retrieve_contract_clauses -> propose_resolution_llm
                  -> evaluate_deterministic_policy
                        ├─ AUTO_APPROVED | READY_TO_POST -> post_erp_resolution -> END
                        ├─ POLICY_BLOCKED -> finalize_blocked -> END
                        ├─ ESCALATED -> finalize_escalated -> END
                        └─ HITL_PAUSED -> human_approval_gate -> evaluate_deterministic_policy (loop)
```

- `human_approval_gate` calls LangGraph `interrupt(payload)` with `case_id`, `tenant_id`, `pause_reason`, `required_role: "finance_approver"`, `required_approvals`, `approvals_received`, `policy_version`, `checkpoint_version`, `eligible_payable_total` and the non-authoritative `recommended_action`. The interrupt is persisted in `langgraph_cp`; the HTTP request ends without holding a database connection.
- `resume_case_workflow` invokes the graph with `Command(resume=...)`. Callers may pin both an observed `checkpoint_id` and `interrupt_id`; supplying only one raises `ValueError`. The reply is revalidated inside the graph: the decision is hashed (floats rejected), policy version is reloaded, stale decisions are re-prompted with `stale_policy_conflict`/`current_policy_version` or rejected with `409 STALE_CASE_CONFLICT`, approvals from a previous policy version are cleared, and `_validate` plus `validate_human_decision` enforce RBAC, eligible `finance_approver` role, no duplicate approver, and dual-approval matching.
- The graph returns `checkpoint_id` and `interrupt_id` from `aget_state` (`_with_checkpoint_identity`) so the service persists them and verifies resume targets against the current case/checkpoint/interrupt identity. `evaluate_deterministic_policy` emits `READY_TO_POST` only after approvals satisfy `required_approvals`; a second approver produces `AWAITING_SECOND_APPROVER` (`HITL_PAUSED`) until met.
- The graph never performs authentication or authorization on request-supplied actor data. `backend/app/services/case_service.py` derives `actor_sub`/`actor_role` from the verified principal, enforces optimistic `expected_checkpoint_version`/`expected_policy_version`, and performs direct audited escalation for ended graph paths (`POLICY_BLOCKED`, `UNKNOWN_OUTCOME`) rather than resuming them.

### 3. Advisory writer locks and checkpoint serialization

`checkpoint_saver(exclusive_thread_id=...)` optionally takes a non-blocking PostgreSQL session advisory lock on the same dedicated connection used by the saver:

- The lock key is the signed 64-bit big-endian prefix of `SHA-256("reconcileos-checkpoint-writer\0" + thread_id)` (`_writer_lock_key`), acquired with `pg_try_advisory_lock`. Deterministic hash collisions can contend unrelated threads.
- Contention raises `CheckpointWriterBusy`; HTTP handlers translate this to `409 CHECKPOINT_WRITER_BUSY` ("Workflow is busy; retry shortly"). Closing the connection releases the lock, including on exceptions and connection loss.
- The saver lock is connection-bound: call sites hold the exclusive saver context across graph execution and the guarded projection when checkpoint consistency is required (for example late-receipt recovery, terminal precision rejection binding, and guarded fresh-key precision-correction admission), while avoiding holding an application pool connection across remote ERP I/O. DDL savers cannot request the exclusive lock.
- **Cooperative limit:** advisory locks only coordinate writers that use the same lock and database. Older/mixed versions that do not take the lock can still write concurrently; they must be drained before relying on this protocol (see Open Items).

### 4. Atomic idempotency state machine

`backend/app/domain/idempotency.py` defines `IdempotencyOutcome` (`IN_FLIGHT`, `ACCEPTED`, `REPLAY_IGNORED`, `FAILED`, `UNKNOWN`) and pure transition selection from canonical payload hashes.

- Table `public.idempotency_records` (RLS, unique `(tenant_id, scope, idempotency_key)`, `CHECK outcome IN (...)`) stores `request_hash`, `outcome`, `erp_posting_id`, `response_json`, timestamps, and (from migration `0002_attempt_generation`) `attempt_generation INTEGER NOT NULL DEFAULT 1 CHECK (attempt_generation >= 1)`.
- `compute_request_hash` canonicalizes JSON (`sort_keys=True`, compact separators, `ensure_ascii=False`, `allow_nan=False`) and rejects every nested `float`. `reserve_idempotency_key_in_session` inserts `IN_FLIGHT` with `ON CONFLICT DO NOTHING`; on conflict it locks the existing row `FOR UPDATE`, compares hashes, and chooses an action:
  - `PROCEED_NEW` -> new or reclaimed attempt;
  - `REPLAY_RETURN_EXISTING` -> same hash and `ACCEPTED`/`REPLAY_IGNORED` returns stored response;
  - `CONFLICT_PAYLOAD_MISMATCH` -> HTTP `409 IDEMPOTENCY_PAYLOAD_MISMATCH`;
  - `CONFLICT_IN_FLIGHT` -> HTTP `409 IDEMPOTENCY_IN_FLIGHT` unless stale after `_STALE_IN_FLIGHT_SECONDS = 120`, which returns `RETRY_AFTER_FAILURE` and increments `attempt_generation` back to `IN_FLIGHT`;
  - `RECONCILE_UNKNOWN` -> HTTP `504 ERP_OUTCOME_UNKNOWN` (decisions) or `WEBHOOK_OUTCOME_UNKNOWN` (webhooks) unless a late-receipt recovery succeeds;
  - `RETRY_AFTER_FAILURE` for `FAILED` retries increments generation; for ERP intents it returns `ERP_INTENT_UNCERTAIN` instead (an old `FAILED` row cannot prove an earlier POST did not reach ERP).
- `complete_idempotency_record` and `reconcile_unknown_record` use compare-and-set transitions on `(tenant_id, scope, key, request_hash, outcome, attempt_generation)`, so a stale worker cannot overwrite a newer attempt's outcome. `reconcile_unknown_record` only transitions `UNKNOWN` -> `ACCEPTED` or `FAILED`.
- Scopes in use: `webhook_invoice` (intake request and intake fence via `lock_active_intake_fence`), `decision:{case_id}` (approval idempotency), `erp_resolution` key `case:{case_id}` (ERP write intent), and `case_fence` (decision fence via `lock_active_case_fence`).

### 5. ERP intent ownership and migration boundary (`0004`–`0007`)

The ERP ledger is not allowed to exist without a vetted owner or an unknown upgrade protocol:

| Revision | Guarantee added |
| :--- | :--- |
| `0001_initial_schema_rls` | Base business tables, RLS/force policies, audit append-only grants, `idempotency_records` schema and outcome check |
| `0002_attempt_generation` | `attempt_generation` NOT NULL default 1, positive check constraint, `alembic_version` SELECT-only grant to app |
| `0003_policy_invariants` | DB check constraints for two-approver high-value, inclusive bounds and `finance_approver` role; repairs historical policy rows with force RLS temporarily suspended inside the migration transaction |
| `0004_erp_intent_owners` | `public.erp_intent_owners` (`intent_id` PK/FK -> `idempotency_records.id`, `tenant_id`, `case_id`, `external_invoice_id`), RLS/force policy, index `(tenant_id, case_id)`, `SELECT, INSERT` grant to `reconcileos_app` |
| `0005_erp_intent_boundary` | Constraint trigger `erp_intent_owner_required` (`AFTER INSERT ... DEFERRABLE INITIALLY DEFERRED`) requires a matching owner whose tenant/case/invoice agree for every `scope = 'erp_resolution'` row; `BEFORE UPDATE` trigger `erp_intent_identity_immutable` forbids changing `id`, `tenant_id` or `scope` of ERP intents |
| `0006_erp_writer_protocol` | Takes `ACCESS EXCLUSIVE` lock on `idempotency_records` (waiting for old INSERTs and their deferred owner checks), adds nullable `erp_writer_protocol integer`, requires `erp_writer_protocol = 1` on new ERP intents, and makes writer protocol immutable on UPDATE |
| `0007_protocol_installation` | Takes `ACCESS EXCLUSIVE` lock on `idempotency_records` first, creates `public.protocol_installation` (singleton boolean PK with `singleton = true`, `epoch uuid NOT NULL` generated by migration), grants `SELECT` to `reconcileos_app` only, revokes checkpoint access; downgrade drops the table |

- `reserve_erp_intent` (in `backend/app/db/idempotency_store.py`) locks the tenant policy row `FOR SHARE`, verifies the evaluated `expected_policy_version`, rechecks active case/intake fences, locks the owning case row when `owner_case_id` is supplied, and reserves the `erp_resolution` intent with `erp_writer_protocol = 1` and an `erp_intent_owners` row in one tenant transaction. A stale policy version returns `POLICY_CHANGED` with no reservation and no ERP call.
- `authorize_erp_dispatch` grants dispatch once while the workflow and exact intent still match, validating case fence, decision intent row/hash/generation (for `APPROVE_POST`), case status/version/thread, and setting `response_json = {"dispatch_authorized": true}`. ERP network I/O happens outside the database transaction; an exact retry returns the existing accepted posting or reconciles unknowns.
- `protocol_installation.epoch` is read only inside a transaction that already took its idempotency record/table lock first, so PostgreSQL retains the table lock until commit and serializes against revision `0007`'s `ACCESS EXCLUSIVE` lock. New first-generation cases record `intake_birth` bound to `(version, epoch, tenant_id, case_id, invoice_id, idempotency_key, generation)`; precision-rejection correction evidence is bound to the same epoch. Re-upgrading after a downgrade generates a new epoch, so epoch equality checks fail conservatively for prior epoch-bound evidence. `/readyz` reads `idempotency_records` before `protocol_installation` and requires revision exactly `0007_protocol_installation` with one non-null epoch.

### 6. Late-receipt reconciliation without double-posting

An ERP `POST` can time out or fail after the ERP committed. The backend records the intent as `UNKNOWN` (and webhook/decision request as `UNKNOWN`) and returns `504` (`ERP_OUTCOME_UNKNOWN` / `WEBHOOK_OUTCOME_UNKNOWN`) with the idempotency key. Recovery is read-only toward ERP:

- On an exact retry with the same idempotency key and payload hash:
  - **Automatic intake (`webhook_invoice`):** if the original attempt is a newly finalized `UNKNOWN` automatic intake, `case_service._recover_late_erp_receipt` looks up `GET /erp/v1/invoices/{invoice_id}/posting-receipt` using the original tenant, invoice and ERP key (`case:{case_id}`). No app database session is held during the GET. The returned `payload_hash` is compared with `hmac.compare_digest` against SHA-256 of the canonical five-field `Resolution` payload (`tenant_id`, `decision`, `payable_amount`, `currency`, `note`) matching the ERP POST serialization.
  - **Human decision (`decision:{case_id}`):** an exact retry of a linked, completed `APPROVE_POST` by the original actor binds the decision hash to the original actor and request; finalization links the completed non-interrupted checkpoint, case version and ERP intent generation. Approval recovery takes the case fence before the checkpoint writer lock, rechecks fence/original request/ERP intent/case version/status under the tenant transaction, and preserves the original approvals.
- On a matching receipt, the service takes the checkpoint writer lock, rechecks the linked checkpoint/request/intent/case, and in one tenant transaction saves `erp_posting_id`, `ACCEPTED` outcomes, case projection, timeline and hash-chained audit event. **No graph resumes and no ERP POST is sent.** The recovery projection rechecks its active generation/fence before writing.
- A missing receipt (`404`) is inconclusive while a write may be in flight; an unavailable receipt store (`503`) or mismatched digest leaves the intent `UNKNOWN`. A mismatched digest records at most one diagnostic timeline entry and audit event under the same locks (deduplicated by a marker on the linked intake) without storing a receipt ID or digest; the case stays unresolved until matching evidence arrives. Overlapping retries either observe the committed recovery or re-read the stored exact replay response; only one ERP POST occurs in total.
- Changed request body is rejected (`409 IDEMPOTENCY_PAYLOAD_MISMATCH`); a fresh idempotency key cannot bypass an existing ERP intent for the same case.
- Scope limits: receipt recovery covers newly linked automatic intakes and linked completed `APPROVE_POST` decisions. `SHORT_PAY`, `REQUEST_CREDIT_MEMO`, historical unlinked decisions, decision exceptions without a completed checkpoint, accepted intents with failed projections, already accepted intents with an unknown HTTP request, dispatch ownership recovery, and some legacy invoice IDs (receipt identity accepts `[A-Za-z0-9_.:-]{1,256}`) remain outside this path and require reconciliation.

### 7. Guarded fresh-key precision-correction admission

An intake rejected with deterministic `FINANCIAL_PRECISION_EXCEEDED` (terminal `erp_match_precision_v1` rejection at `checkpoint_version = 1`) can be corrected by a fresh `webhook_invoice` intake for the same external invoice only through one guarded admission (`backend/app/services/precision_admission.py::admit_precision_correction_in_session`); any inadmissible fresh-key attempt returns `409 DUPLICATE_INVOICE`, and the path never mutates or reuses the original receipt:

- **BEARER origin only:** admission requires `WebhookOrigin.BEARER` and actor role in `analyst`, `finance_approver`, `tenant_admin`; signed, attested-signed and internal-demo origins are outside this predicate.
- **Original evidence binding:** the fresh idempotency key must differ from the original key. The original immutable `ACCEPTED` `webhook_invoice` receipt, exact `request_hash`, generation-1 reservation, strict-integer checkpoint link (`version`, `generation`, `case_version`), and the single `INTAKE_VALIDATION_REJECTED` audit event must match the requesting actor/tenant/case. The case must still be `POLICY_BLOCKED`/`FINANCIAL_PRECISION_EXCEEDED` at `checkpoint_version = 1` with no ERP posting ID and no ERP history, and both epoch-bound proofs (`intake_birth` and `precision_rejection_evidence`) must match the current `protocol_installation.epoch`.
- **Locking and atomicity:** admission runs under the caller's exclusive checkpoint saver lock (`checkpoint_saver(ddl=False, exclusive_thread_id=...)`) in a `READ COMMITTED` tenant transaction. Lock order in `admit_precision_correction_in_session` is: (1) fresh intake fence — `lock_active_intake_fence` locks the fresh `webhook_invoice` `idempotency_records` row `FOR UPDATE` (and, for generation `>= 2`, verifies the stored `pre_admission_retry` marker on that locked row); (2) original immutable receipt lock `FOR UPDATE` inside `original_rejection_caller_matches`; (3) shared authoritative case row lock (`FOR UPDATE`) via `lock_case_and_check_erp_history`, checking recorded ERP history under that held case fence; (4) read `public.protocol_installation.epoch` strictly after the `idempotency_records` locks to match revision `0007` DDL lock order; (5) the later case read reuses the already-held lock. Terminal checkpoint validation (`validate_precision_rejection_checkpoint`), fence/evidence drift, or conflicting ERP history reject admission conservatively with no ERP POST.
- **Rejection codes:** an exact replay of the original precision-rejected intake (same idempotency key and payload) still returns `422 FINANCIAL_PRECISION_EXCEEDED`; any inadmissible fresh-key correction for the same invoice returns `409 DUPLICATE_INVOICE` with zero ERP POSTs.
- **Admission transition:** one tenant transaction resets the case to `INGESTING` at `checkpoint_version = 2` while retaining the original `intake_birth`, adopts the fresh key as `intake_owner`, clears the fresh key's marker to SQL `NULL` (`sqlalchemy.null()`), and appends `INTAKE_CORRECTION_ADMITTED`. Subsequent workflow execution under the fresh key follows normal policy, idempotency and ERP-intent rules (including the `SUPPLIER_IDENTITY_UNVERIFIED` gate for bearer origin).
- **Retryable `pre_admission_retry` marker:** if pre-admission validation hits `CHECKPOINT_WRITER_BUSY`, the fresh reservation is released as `FAILED` with `response_json = {"pre_admission_retry": "CHECKPOINT_WRITER_BUSY", "case_id": ...}` so the same key and payload can retry at generation `>= 2` instead of burning the key as `DUPLICATE_INVOICE`. While the marker is stored, `/api/v1/cases/{case_id}/audit` projects `response_json` as `null` (marker redacted); admission/completion/failure clears it to SQL `NULL`. Concurrent fresh keys admit at most one correction and all rejection paths issue zero ERP POSTs.

## Architecture

```
HTTP caller (JWT / signed webhook, X-Idempotency-Key)
        │
        ▼
case_service reserve idempotency record (tenant_session, generation N)
        │
        ├─ decision/webhook fence row lock + case row lock + policy row lock
        ▼
LangGraph graph (AsyncPostgresSaver in langgraph_cp, exclusive advisory thread lock)
  ingest -> ERP fetch/match -> scanner -> retrieval -> LLM proposal
        -> deterministic policy [interrupt() -> resume] -> ERP intent reserve
        │
        ▼
reserve_erp_intent: policy FOR SHARE, fences, erp_intent_owners + IN_FLIGHT
        │
        ├─ authorize_erp_dispatch (one-shot claim)
        ▼
LegacyERPClient POST (retries 429/503 reads; POST ambiguity -> UNKNOWN_OUTCOME)
        │
        ├─ 2xx -> complete ACCEPTED + case/timeline/audit projection
        ├─ definitive failure -> FAILED
        └─ ambiguous/timeout -> UNKNOWN -> 504
                                   │ exact retry
                                   ▼
                 read-only posting-receipt lookup
                   ├─ matching payload_hash -> ACCEPTED projection (no POST)
                   └─ 404 / 503 / mismatch -> remains UNKNOWN
```

## Alternatives Considered & Trade-offs

| Alternative | Why not chosen | Trade-offs accepted here |
| :--- | :--- | :--- |
| **Stateless job queue (Celery/RQ + Redis/SQS)** | Pausing for a human approver requires external task correlation; exactly-once ERP semantics still need a database ledger; checkpoints and idempotency would live in two consistency domains. | Postgres-backed checkpoints and the idempotency ledger share one transactional store and RLS/role boundaries; the cost is coupling workflow persistence to PostgreSQL availability and migration discipline. |
| **Durable execution engine (e.g. Temporal)** | Adds a separate cluster/control plane beyond the v1 FDE deployment scope and a second data store outside the existing RLS model. | LangGraph plus `AsyncPostgresSaver` gives interrupt/resume and strict serialization with existing infrastructure; we accept manual writer-lock/late-receipt protocols described above instead of engine-provided activity semantics. |
| **In-memory/Redis checkpoints** | Lost on restart; insufficient durability for financial approvals. | Durable PostgreSQL checkpoints in `langgraph_cp`; we accept the operational need to bootstrap the checkpoint schema and verify its migration level in `/readyz`. |
| **In-database status machine without a graph** | Simpler, but loses explicit node history, contract retrieval/proposal steps, and native `interrupt()` state semantics demonstrated by the product. | Graph state is audit-friendly and replayable, while decisions still live in deterministic policy and ledger tables rather than trusted model output. |
| **Automatic retry of ambiguous ERP POSTs** | Retrying a POST after a timeout can duplicate posting if the ERP does not enforce idempotency or if the key differs; treating timeout as failure can under-report committed postings. | Ambiguous POSTs become `UNKNOWN` and stop; exact retries perform read-only receipt verification. We accept that some cases remain unresolved until matching evidence is available or an operator reconciles them. |
| **Single migration-only ownership without triggers** | Application code could insert ERP intents without owner linkage or alter intent identity during refactors. | Database triggers enforce ownership and immutability (`0005`/`0006`), at the cost of stricter migration/upgrade coordination and trigger checks in `/readyz`. |

## Security Properties & Operational Limits

- **Guaranteed:** duplicate webhook/decision retries with the same key and payload return stored outcomes or recover via read-only receipt proof; same key with a different payload returns `409`; concurrent writers on the same workflow thread are rejected with `409 CHECKPOINT_WRITER_BUSY` when using the exclusive lock; ERP intents require a matching case owner and writer protocol 1; ERP intent identity/writer protocol are immutable after insert; ambiguous ERP outcomes never auto-post twice; unknown transitions only move to `ACCEPTED`/`FAILED` via compare-and-set on outcome and generation; checkpointer refuses non-strict msgpack.
- **Known open items (deferred backlog):**
  1. **Mixed-version writer drain:** advisory locks are cooperative. Older/uncoordinated workers that do not use `checkpoint_saver(exclusive_thread_id=...)` can still write checkpoints concurrently; drain all old writers before relying on the lock during a deploy.
  2. **Historical escalation:** unidentified HITL pauses (rows with neither persisted checkpoint nor interrupt identity) are not eligible for direct escalation; the existing path handles ended graph paths (`POLICY_BLOCKED`, `UNKNOWN_OUTCOME`) only. A safe implementation needs evidence/coordination ruling out an outstanding graph writer (e.g. a durable graph-writer fence enforced at checkpoint writes, or an established quiescence/provenance mechanism). Historical pause/escalation remains open.
  3. **Preauthorized historical dispatch:** previously authorized external ERP dispatch (including abandoned dispatch ownership or authorization evidence recorded under earlier protocol versions/epochs) is not fully covered by exact-retry receipt recovery; reconcile with the ERP operator rather than re-posting.
  4. **Earlier crash windows and lease rollover:** a crash between checkpoint write and relational projection, aged case-fence reclaim after 120 seconds while an old worker may still advance the checkpointer, accepted intents with failed projections, and legacy/unlinked historical cases still require reconciliation or future durable fencing. The epoch alone does not prove complete history or authorize correction, and age-based reclaim is unchanged.
  5. **Receipt scope:** `SHORT_PAY`/`REQUEST_CREDIT_MEMO` unknown outcomes and historical unlinked decisions require manual/external reconciliation; some legacy invoice identifiers cannot use the receipt lookup contract (`[A-Za-z0-9_.:-]{1,256}`).
- **Operational limits:** each paused workflow is one row set in `langgraph_cp`; no TTL cleanup is implemented. `thread_id` is not authorization. Postgres advisory locks are per-database and connection-bound. Downgrading `0007` drops the installation epoch and requires a full re-upgrade with a fresh epoch; in-flight `UNKNOWN` intents must be reconciled before coordinate migration cutovers. Strict msgpack means graph state schema changes must stay JSON/primitive-safe.

## Verification

| Check | Location | Covers |
| :--- | :--- | :--- |
| Graph HITL, strict checkpoints, writer locks | `backend/tests/test_graph_hitl.py` | Interrupt/resume, pinned checkpoint/interrupt identity, stale policy revalidation, dual approval, precision rejection outcome, PostgreSQL strict checkpoint round-trip (with PG16 configured) |
| Idempotency transitions and hashing | `backend/tests/test_idempotency.py` | Outcome machine, payload hash float rejection, generation fencing |
| Live API E2E (PG16) | `backend/tests/test_api_e2e.py` (disposable isolated PostgreSQL 16 test database only) | Duplicate/replay/mismatch, HITL resume, `409 STALE_CASE_CONFLICT`, `403 DUPLICATE_APPROVER`, `504` unknown without double-post, late intake/decision receipt recovery, concurrent mismatch diagnostics, checkpoint writer contention retry, 422 precision replay, guarded fresh-key precision-correction admission (`BEARER` only), concurrent admission once, retryable `pre_admission_retry` busy marker redacted from `/audit` and cleared to SQL `NULL`, and supplier provenance/origin replay |
| ERP intent boundaries | `backend/tests/test_erp_intent_boundary.py` (disposable isolated PostgreSQL 16 test database only) | Trigger ownership checks, upgrade wait for old writers, replay/reconciliation |
| Protocol installation epoch | `backend/tests/test_protocol_installation.py` (disposable isolated PostgreSQL 16 test database only; mutates grants/epoch and runs real downgrade/upgrade — never run against a customer or deployment database) | App SELECT-only epoch, checkpoint denial, downgrade/re-upgrade fresh epoch, concurrent readiness lock ordering |
| Policy/intent ordering | `backend/tests/test_policy_intent_order.py` (disposable isolated PostgreSQL 16 test database only) | `FOR SHARE` vs `FOR UPDATE` lock ordering, stale version rejects reservation with zero ERP HTTP |
| Quality gates | `ruff check backend legacy_erp`; `mypy --strict app` in `backend/` and `legacy_erp/` separately; `pytest backend/tests -v` (disposable isolated PostgreSQL 16 test database only); `alembic check` | Static and integration verification after final edits |

Compose smoke tests additionally exercise `POST /api/v1/simulator/run` (`duplicate_webhook_replay`, `flaky_erp_503_schema_drift`) and `/readyz` against a live migrated PostgreSQL 16 instance.
