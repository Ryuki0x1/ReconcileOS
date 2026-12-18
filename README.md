# ReconcileOS

**Autonomous Invoice, Purchase Order & Contract Exception Resolution Engine** — a multi-tenant Forward Deployed AI Engineering (FDE) showcase combining deterministic financial guardrails, stateful human-in-the-loop (HITL) orchestration, PostgreSQL 16 Forced Row-Level Security (RLS), and a simulated messy legacy ERP.

ReconcileOS ingests vendor invoices, purchase orders, goods receipts, contracts, and untrusted dispute emails; detects discrepancies and prompt-injection attempts; pauses ambiguous or high-value exceptions for role-gated human approval; and executes idempotent ERP write-backs with an append-only audit trail.

## Architecture

```mermaid
flowchart LR
    Ingest["Signed Webhook / 6-Scenario Simulator"] --> API["FastAPI + JWT/RBAC API (:8000)"]
    UI["HITL Ops Workbench SPA (:5173)"] --> API
    API --> Graph["LangGraph StateGraph (interrupt() HITL)"]
    Graph --> Guardrails["Decimal 3-Way Match, Policy Engine & Injection Scanner"]
    Graph --> Retrieval["Hybrid pgvector + tsvector RRF Retrieval"]
    Graph --> AI["LLM Adapter (Mock / Azure OpenAI & Foundry)"]
    Graph --> CP["PostgreSQL 16 langgraph_cp (strict msgpack)"]
    API --> PG["PostgreSQL 16 Forced RLS (4-Role Isolation)"]
    Graph --> ERP["Simulated Messy Legacy ERP (:8001)"]
```

## Core Engineering & Security Guarantees

- **4-Role PostgreSQL 16 Forced RLS:** Strictly separates `reconcileos_owner` (non-login `BYPASSRLS` owner), `reconcileos_migrator` (Alembic & checkpoint bootstrap only), `reconcileos_app` (`NOSUPERUSER NOBYPASSRLS`, transaction-local `app.current_tenant_id`, zero `langgraph_cp` access), and `reconcileos_checkpoint` (`AsyncPostgresSaver` DML only in `langgraph_cp`). Startup verifies role privileges and rejects excess grants; `/readyz` additionally validates required grants, Alembic head (`0007_protocol_installation`), forced RLS, triggers, installation epoch, and checkpoint storage.
- **LLM Proposes, Deterministic `Decimal` Policy Decides:** Zero binary floats in financial math, monetary API schemas, idempotency hashes, or checkpoints. All 3-way match calculations, threshold checks, and dual-approval invariants run deterministically. Dispute emails and invoice metadata pass a fail-closed prompt-injection scanner before retrieval or LLM calls, and signed-webhook supplier provenance follows tenant-scoped attestation rules (see [`docs/webhook-supplier-attestation.md`](docs/webhook-supplier-attestation.md)).
- **Stateful HITL & Durable Idempotency:** LangGraph `StateGraph` runs with `LANGGRAPH_STRICT_MSGPACK=true` and `JsonPlusSerializer(allowed_msgpack_modules=None)`. Every intake, decision (`decision:{case_id}`), and ERP write-back enforces durable idempotency, fenced ownership, crash/timeout recovery (`ERP_OUTCOME_UNKNOWN`), and guarded fresh-key precision corrections.
- **Zero-Cost Local Default & Enterprise AI Ready:** Defaults to `LLM_PROVIDER=mock` with zero external calls or credentials required. Supports Azure OpenAI / AI Foundry (`classic` and `foundry_v1`, explicit `AZURE_OPENAI_API_VERSION`, Entra ID Workload Identity) and opt-in redacted LangSmith tracing.
- **Verified Safety & CI Gates:** 16-case Golden Eval Gate (`0%` false-approval tolerance), `272` PostgreSQL 16 backend tests (including live RLS penetration tests), `9` Legacy ERP tests, and a 5-job SHA-pinned GitHub Actions pipeline ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)): `backend-lint-typecheck`, `backend-pg16-rls-evals`, `frontend-typecheck-build`, `compose-and-helm-validate`, and `security-and-container-hygiene`.

## Local Quickstart (Docker Compose)

> `docker-compose.yml` is for local development only. Never reuse its default credentials outside `APP_ENV=local`.

Start the full offline stack (`postgres`, `migrate`, `seed`, `legacy-erp`, `backend`, `frontend`):

```powershell
# Optional: copy .env.example to .env and set matching local passwords across
# POSTGRES_PASSWORD/MIGRATOR_DB_PASSWORD/APP_DB_PASSWORD/CHECKPOINT_DB_PASSWORD
# and every DATABASE_URL_* entry (see docs/DEPLOYMENT_RUNBOOK.md Section 2.1).
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

Verify service health:

```powershell
Invoke-RestMethod http://localhost:8000/readyz   # -> status=ready
Invoke-RestMethod http://127.0.0.1:8001/healthz  # -> status=ok, service=legacy_erp
Invoke-RestMethod http://localhost:5173/healthz  # -> ok
```

Open the HITL Operations Workbench at **`http://localhost:5173`**.

For Vite hot-reload development against the running Compose backend:

```powershell
docker compose stop frontend
npm --prefix frontend run dev
```

Tear down containers and local volumes:

```powershell
docker compose down -v
```

## Verification & Test Commands

```powershell
# Backend & Legacy ERP lint and strict type checks
ruff check backend legacy_erp
mypy --strict backend/app
mypy --strict legacy_erp/app

# Test suites (backend integration tests require PostgreSQL 16 + pgvector)
pytest backend/tests -v
pytest legacy_erp/tests -v

# Frontend typecheck and production build
npm --prefix frontend run typecheck
npm --prefix frontend run build

# Compose validation
docker compose config --quiet
```

## Repository Map & Documentation

| Path | Description |
| :--- | :--- |
| [`backend/`](backend/) | FastAPI API, LangGraph HITL workflow, `Decimal` domain engines, Alembic migrations (`0001`–`0007`), AI/retrieval adapters, Golden Eval harness, and pytest suite |
| [`frontend/`](frontend/) | Vite 8 + React 19 + TypeScript 7 + Tailwind v4 HITL Operations Workbench (`WorkbenchView`, `PolicyView`, `EvalsView`, non-root nginx Dockerfile) |
| [`legacy_erp/`](legacy_erp/) | Standalone messy Legacy ERP simulator (`503` chaos, schema drift, SQLite-backed idempotent write-back) |
| [`postgres/`](postgres/) | PostgreSQL 16 + `pgvector` Dockerfile and 4-role initialization script |
| [`deploy/helm/reconcileos/`](deploy/helm/reconcileos/) | Kubernetes Helm v2 chart (`reconcileos` `0.1.0`) with split Secrets/SAs, NetworkPolicies, migrator hooks, and Azure Workload Identity support |
| [`.github/workflows/ci.yml`](.github/workflows/ci.yml) | 5-job SHA-pinned GitHub Actions CI pipeline |
| [`docs/DEPLOYMENT_RUNBOOK.md`](docs/DEPLOYMENT_RUNBOOK.md) | FDE deployment, Azure override, Helm cutover/rollback, and incident runbook |
| [`docs/webhook-supplier-attestation.md`](docs/webhook-supplier-attestation.md) | Signed webhook supplier-attestation trust boundary |
| [`docs/adr/001-rls-tenant-isolation.md`](docs/adr/001-rls-tenant-isolation.md) | ADR-001: PostgreSQL Forced Row-Level Security for Multi-Tenant Isolation |
| [`docs/adr/002-deterministic-policy-vs-llm.md`](docs/adr/002-deterministic-policy-vs-llm.md) | ADR-002: LLM Proposes, Deterministic `Decimal` Policy Decides |
| [`docs/adr/003-langgraph-hitl-idempotency.md`](docs/adr/003-langgraph-hitl-idempotency.md) | ADR-003: Stateful LangGraph HITL with Durable Idempotency and ERP Intent Boundaries |

## Known Gaps, Planned Security Hunt & Roadmap

### Known Gaps Before Live Enterprise Production

- **Identity & SSO:** Replace HS256 demo tokens with customer OIDC / Entra ID SSO and IdP group-to-role mapping.
- **External ERP Connectors:** Replace the simulated `legacy_erp` service with live SAP / NetSuite / Oracle OAuth and webhook connectors.
- **Cloud & Observability Verification:** Complete live Azure OpenAI / AI Foundry + Entra ID Workload Identity verification, live Kubernetes Helm cluster deployment, Key Vault CSI secret rotation, and Prometheus / OpenTelemetry metrics with SLO alerts.
- **Distributed Edge Cases:** See [`docs/adr/003-langgraph-hitl-idempotency.md`](docs/adr/003-langgraph-hitl-idempotency.md) for documented open items including mixed-version writer drain during upgrades, historical unlinked HITL escalation, preauthorized historical dispatch reconciliation, and earlier crash-window / 120s lease-rollover recovery.

### Planned Adversarial Security Hunt (Hunt-First, Public GitHub Issues)

The next milestone is a dedicated white-box and black-box cybersecurity run-through using [Strix](https://github.com/usestrix/strix) against the local stack and source repository, covering multi-tenant RLS/IDOR, JWT/RBAC and demo-mode boundaries, signed webhook attestation, concurrency and idempotency abuse, indirect prompt-injection / retrieval isolation, and SPA/nginx/Helm configuration.

- **Hunt-first discipline:** This run is scoped strictly to discovering gaps, validating proof-of-concept exploits, and opening transparent GitHub Issues for every confirmed finding — **not patching during the hunt** — followed by tracked remediation PRs linked to each issue.

### Next Proof-of-Work Milestones

1. Adversarial security hunt and public GitHub Issue triage (Strix + manual PoC verification).
2. Real-life messy invoice, PO, receipt, and vendor contract datasets ingested via signed webhooks, paired with live Azure OpenAI / LangSmith latency, cost, and `0%` false-approval benchmarks.
3. Tracked remediation PRs closing filed security issues with regression tests.
4. Local Kubernetes (`kind`) Helm deployment, upgrade/rollback drill, and pod-restart chaos soak test.
5. UI polish (including `/evals` digest column layout) and visual walkthrough assets.

---

*Note: UI screenshots and visual walkthrough assets will be added in a follow-up visual polish pass.*
