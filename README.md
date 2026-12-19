<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/reconcileos-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/media/reconcileos-light.svg" />
    <img alt="ReconcileOS" src="docs/media/reconcileos-light.svg" width="320" />
  </picture>
</p>

<p align="center">
  <strong>AI proposes. Deterministic policy decides.</strong><br />
  Reconcile invoices against purchase orders, delivery records and contract terms.
</p>

## Desktop workbench

[![ReconcileOS desktop workbench with a synthetic partial-delivery case](docs/media/phase4-desktop-1440.png)](docs/media/phase4-desktop-1440.png)

The light workbench shows the exception queue, invoice comparison, and decision panel together. Amounts use aligned digits with a plain zero. The desktop combines shadcn buttons, the Rare UI review filter, and the Magic UI scroll indicator. See [component credits and license terms](frontend/src/components/ui/THIRD_PARTY_NOTICES.md); the Vite build emits the same notices at `/THIRD_PARTY_NOTICES.md`.

<p align="center">
  <a href="docs/media/reconcileos-promo-22s.mp4">
    <img alt="ReconcileOS 22-second invoice exception explainer" src="docs/media/reconcileos-promo-preview.gif" width="100%" />
  </a>
  <br />
  <sub><em>22-second invoice exception explainer — click to open the full 1080p 60fps video with audio (<a href="docs/media/reconcileos-promo-22s.mp4"><code>reconcileos-promo-22s.mp4</code></a>).</em></sub>
</p>

<p align="center">
  <a href="https://github.com/Ryuki0x1/ReconcileOS/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Ryuki0x1/ReconcileOS/actions/workflows/ci.yml/badge.svg" /></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-00643E?style=flat-square&logo=python&logoColor=white" />
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.168-0D1117?style=flat-square&logo=fastapi&logoColor=white" />
  <img alt="PostgreSQL 16 RLS" src="https://img.shields.io/badge/PostgreSQL_16-Forced_RLS-0D1117?style=flat-square&logo=postgresql&logoColor=white" />
  <img alt="LangGraph HITL" src="https://img.shields.io/badge/LangGraph-HITL_%7C_Strict_Msgpack-0D1117?style=flat-square" />
  <img alt="React 19" src="https://img.shields.io/badge/React-19-0D1117?style=flat-square&logo=react&logoColor=61DAFB" />
  <img alt="Golden Evals" src="https://img.shields.io/badge/Golden_Evals-16%2F16_%C2%B7_0%25_False_Approvals-059669?style=flat-square" />
</p>

- **Enforce tenant isolation in PostgreSQL:** 4-role Forced RLS (`NOBYPASSRLS`) with startup and `/readyz` privilege drift verification.
- **AI proposes, deterministic `Decimal` policy decides:** Exact-`Decimal` 3-way match, fail-closed prompt-injection quarantine, and `0%` false-approval Golden Eval gating.
- **Pause, approve, and post without double-writes:** Stateful LangGraph `interrupt()` HITL (`strict msgpack`), durable idempotency, and read-only ERP receipt reconciliation.

---

## About

Enterprise accounts payable and procurement teams lose hours and leak capital reconciling messy vendor invoices against purchase orders, partial goods receipts, tiered contract clauses, and free-form supplier dispute emails. **ReconcileOS** automates exception intake, evidence retrieval, variance analysis, and ERP write-back without ever handing financial authority to a language model.

An advisory LangGraph workflow gathers tenant-scoped hybrid `pgvector` + full-text contract citations and drafts structured resolution proposals, while deterministic exact-`Decimal` 3-way match math, tenant policy guardrails, fail-closed prompt-injection quarantine, PostgreSQL 16 Forced Row-Level Security, and human-in-the-loop (`interrupt()`) approvals govern every decision before an idempotent ERP write-back is issued.

## Product Highlights

| | | |
| :---: | :---: | :---: |
| <img alt="Exact Decimal 3-way match and clause provenance" src="docs/media/feature-3way-match.png" /><br />**Three-Way Match & Contract Evidence** | <img alt="Fail-closed prompt-injection quarantine shield" src="docs/media/feature-injection-shield.png" /><br />**Prompt Injection Quarantine** | <img alt="Sixteen evaluation cases" src="docs/media/feature-guarantees.png" /><br />**16 Golden Evaluation Cases** |

<details>
<summary><strong>Live Workbench UI screenshots (Golden Eval Gate &amp; Tenant Policy Guardrails)</strong></summary>

| | |
| :---: | :---: |
| <img alt="Live 16-case Golden Eval Gate scorecard" src="docs/media/evals-scorecard.png" /><br />**Live 16-Case Golden Eval Gate (`16/16 PASS`)** | <img alt="ReconcileOS Tenant Policy Guardrails view showing role-gated policy thresholds and locked server invariants" src="docs/media/policy-guardrails.png" /><br />**Role-Gated Tenant Policy Guardrails** |

</details>

---

## Local Quickstart (Docker Compose)

**Prerequisites** — Git and Docker Engine with Compose v2 (`docker compose`).

> `docker-compose.yml` is for local development only. Never reuse its default credentials outside `APP_ENV=local`.

Start the full stack with mock AI and built-in local defaults. If you copy `.env.example`, follow the [local credential setup](docs/SELF_HOSTING.md#option-1-local-self-hosting-with-docker-compose).

```sh
git clone https://github.com/Ryuki0x1/ReconcileOS.git
cd ReconcileOS
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

Once the backend is healthy, check the API, ERP, and frontend. Use `curl` in a POSIX shell:

```sh
curl -fsS http://localhost:8000/healthz
curl -fsS http://localhost:8000/readyz
curl -fsS http://127.0.0.1:8001/healthz
curl -fsS http://localhost:5173/healthz
```

Or use PowerShell:

```powershell
Invoke-RestMethod http://localhost:8000/healthz
Invoke-RestMethod http://localhost:8000/readyz
Invoke-RestMethod http://127.0.0.1:8001/healthz
Invoke-RestMethod http://localhost:5173/healthz
```

Open the HITL Operations Workbench at **<http://localhost:5173>**.

### 2-Minute First-Run Tour

- Choose **Acme Industrial (ACME)** and the `finance_approver` role.
- Run **Contract-tier price variance** and follow **Open source citation** to the contract evidence.
- Run **Partial delivery / short-pay**, submit **Short-Pay** for `600.00`, review the decision receipt, and inspect the append-only **Audit** trail.
- Open **Eval & guardrails**, select **Run Golden Eval**, and inspect the scorecard. [Full walkthrough](docs/SELF_HOSTING.md#step-by-step-usage-walkthrough)

For Vite hot reload with Node.js 22.12+, run:

```sh
docker compose stop frontend
npm --prefix frontend ci
npm --prefix frontend run dev
```

Use `docker compose down` to stop the stack. `docker compose down -v` also deletes the local PostgreSQL and ERP data volumes.

## Self-Hosting & Deployment Options

| Option | Use it for | Guide |
| :--- | :--- | :--- |
| Local Offline Compose | First runs, development, and demos with mock AI | [Compose setup](docs/SELF_HOSTING.md#option-1-local-self-hosting-with-docker-compose) |
| Azure OpenAI / AI Foundry | Hosted structured proposals and embeddings with API key or Entra ID authentication | [Azure setup](docs/SELF_HOSTING.md#option-2-self-hosting-with-azure-openai--azure-ai-foundry) |
| Kubernetes via Helm | Production with external PostgreSQL 16, split Secrets, and TLS ingress | [Helm setup](docs/SELF_HOSTING.md#option-3-self-hosting-on-kubernetes-via-helm) |

See the [Self-Hosting Guide](docs/SELF_HOSTING.md) for setup and the [Deployment Runbook](docs/DEPLOYMENT_RUNBOOK.md) for upgrades, rollback, and incident response.

## Read-only MCP access

The optional [local MCP server](mcp-server/README.md) lets an MCP client inspect reconciliation cases through the existing FastAPI API. It exposes `list_cases` and `get_case_summary` to a tenant-bound auditor. The `get_audit_summary` tool requires explicit opt-in and case-level permission, and returns only event kinds and timestamps. Finance decisions stay in the workbench. See the [setup and live verification guide](mcp-server/README.md) for client configuration and local PostgreSQL tests.

## Project status

| Stage | Status |
| --- | --- |
| V1 · Reconciliation, policy, and approvals | Published, with a simulated ERP and self-hosting guide |
| Phase 4 · Desktop workbench | Light layout, shared components, and clearer numerals implemented on the update branch |
| Phase 4 · Local MCP | Implemented and tested against FastAPI and PostgreSQL tenant isolation |
| Enterprise rollout | Live ERP connectors and remote MCP authorization remain future work |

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

## Verification & Test Commands

```powershell
# Lint from the repository root
ruff check backend legacy_erp

# Type-check each service separately because both use a top-level app package
Push-Location backend
mypy --strict app
Pop-Location
Push-Location legacy_erp
mypy --strict app
Pop-Location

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
| [`docs/media/`](docs/media/) | SVG brand wordmarks, 22s promo MP4, animated GIF preview, motion stills, and live Workbench screenshots |
| [`docs/SELF_HOSTING.md`](docs/SELF_HOSTING.md) | Compose, Azure OpenAI / AI Foundry, Helm, and the first-run Workbench walkthrough |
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
5. UI polish (including `/evals` digest column layout) and expanded demo walkthrough recordings.
