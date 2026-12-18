# ReconcileOS Forward Deployed Engineer Deployment & Incident Runbook

This runbook is for a Forward Deployed Engineer (FDE) deploying and operating ReconcileOS on a customer environment: local Docker Compose, Azure OpenAI / AI Foundry, and Kubernetes via the Helm chart in `deploy/helm/reconcileos/`. It describes the repository's actual roles, environment variables, routes and migrations (`0001_initial_schema_rls` through `0007_protocol_installation`). Companion design rationale lives in:

- `docs/adr/001-rls-tenant-isolation.md`
- `docs/adr/002-deterministic-policy-vs-llm.md`
- `docs/adr/003-langgraph-hitl-idempotency.md`
- `docs/webhook-supplier-attestation.md` (signed webhook supplier-attestation boundary)

---

## 1. Prerequisites & Security Boundaries

### 1.1 Runtime prerequisites

| Component | Requirement |
| :--- | :--- |
| Backend runtime | Python `>=3.12,<3.14` (`backend/pyproject.toml`, image `python:3.12-slim`, non-root `uid=10001`) |
| Frontend | Node/npm for Vite SPA (`frontend/`), `npm --prefix frontend run build` |
| Database | PostgreSQL 16 with `pgvector`, image `pgvector/pgvector:1.0.0-pg16` (Compose `postgres/Dockerfile`, Helm bundled Postgres default image). `vector` extension and `langgraph_cp` schema must exist. |
| Local orchestration | Docker Engine with Compose v2 (`docker compose`) |
| Kubernetes | Kubernetes cluster + Helm v3 (`deploy/helm/reconcileos/`), `kubectl`, ingress controller (`networkPolicy.ingressNamespaceSelector` defaults to `matchLabels: {kubernetes.io/metadata.name: ingress-nginx}` and must match the cluster's actual ingress controller namespace) |
| Legacy ERP | Simulated service built from `legacy_erp/` (port `8001`), health `GET /healthz`, shared ASCII service key `LEGACY_ERP_API_KEY` |

### 1.2 Four-role database boundary

Created by `postgres/init/01-roles-and-extensions.sh` on first database initialization:

| Role | Login | Privileges | Used by |
| :--- | :---: | :--- | :--- |
| `reconcileos_owner` | No | `NOSUPERUSER BYPASSRLS`, owns `public` and `langgraph_cp` objects | Only via `SET ROLE reconcileos_owner` inside migrator sessions |
| `reconcileos_migrator` | Yes | `NOSUPERUSER NOBYPASSRLS`, member of `reconcileos_owner` | Alembic (`DATABASE_URL_MIGRATOR`) and checkpoint bootstrap (`DATABASE_URL_CHECKPOINT_DDL`). **Never** mounted into runtime API pods/services. |
| `reconcileos_app` | Yes | `NOSUPERUSER NOBYPASSRLS`; least-privilege DML on `public` tenant tables, `SELECT/INSERT` only on `audit_events`/`erp_intent_owners`, `SELECT` on `alembic_version`/`protocol_installation`; no `langgraph_cp` access, no `CREATE` on `public`, no object ownership | FastAPI runtime (`DATABASE_URL_APP`) |
| `reconcileos_checkpoint` | Yes | `NOSUPERUSER NOBYPASSRLS`; DML only on the four tables/sequences in `langgraph_cp`; no `public` access | `AsyncPostgresSaver` runtime (`DATABASE_URL_CHECKPOINT` with `search_path=langgraph_cp`) |

### 1.3 Secrets separation and configuration invariants

Keep distinct secrets and never commit them. `.env.example` contains placeholders only; do not reuse its values outside `APP_ENV=local`.

| Secret / variable | Holder | Notes |
| :--- | :--- | :--- |
| `DATABASE_URL_APP` | API runtime Secret | `postgresql+psycopg://reconcileos_app:<secret>@<host>:5432/reconcileos` |
| `DATABASE_URL_CHECKPOINT` | API runtime Secret | `postgresql://reconcileos_checkpoint:<secret>@<host>:5432/reconcileos?options=-csearch_path%3Dlanggraph_cp` |
| `DATABASE_URL_MIGRATOR` | Migration job / migrator Secret only | `postgresql+psycopg://reconcileos_migrator:<secret>@<host>:5432/reconcileos` |
| `DATABASE_URL_CHECKPOINT_DDL` | Migration job only | `reconcileos_migrator` URL with `options=-csearch_path%3Dlanggraph_cp` |
| `JWT_SECRET_KEY` | API runtime Secret | At least 32 bytes; HS256 signing key (`JWT_ISSUER=reconcileos`, `JWT_AUDIENCE=reconcileos-api`, `JWT_EXPIRE_MINUTES=120`) |
| `LEGACY_ERP_API_KEY` | API + Legacy ERP Secret | Non-empty ASCII, sent as `X-ERP-API-Key`; demo default rejected when `APP_ENV != local` |
| `AZURE_OPENAI_API_KEY` | API runtime Secret (only when not using Workload Identity) | Omit/leave empty with `AZURE_USE_WORKLOAD_IDENTITY=true` |
| `LANGSMITH_API_KEY` | API runtime Secret (optional) | Required if `LANGSMITH_TRACING=true` or `LANGCHAIN_TRACING_V2=true` (Helm pins `LANGCHAIN_TRACING_V2="false"` and requires `secrets.langsmithApiKey` non-blank and the key present when `langsmith.tracing=true`) |
| `WEBHOOK_TENANT_SECRETS` | API runtime env/Secret | JSON object mapping canonical tenant UUID -> >=32 ASCII-byte HMAC secret; secrets must be unique |
| `WEBHOOK_SUPPLIER_ATTESTING_TENANT_IDS` | API runtime env/Secret | JSON array of canonical tenant UUIDs; each must have a webhook secret. Defaults to `[]`; enable only per `docs/webhook-supplier-attestation.md` |
| `POSTGRES_PASSWORD`, `MIGRATOR_DB_PASSWORD`, `APP_DB_PASSWORD`, `CHECKPOINT_DB_PASSWORD` | Compose Postgres init; Helm bundled PostgreSQL bootstrap | Local bootstrap passwords for `postgres`, migrator, app, checkpoint roles. In Helm they are read from `secrets.migratorExistingSecret` only when `bundledPostgres.enabled=true` |

Enforcement performed by `backend/app/config.py` at process start:

- `JWT_SECRET_KEY` >= 32 bytes; `LEGACY_ERP_API_KEY` non-empty ASCII.
- When `APP_ENV` is `staging` or `prod`, database URLs containing development markers (`app_local_dev_pw`, `checkpoint_local_dev_pw`, `migrator_local_dev_pw`, `postgres_local_dev_pw`, `change_me`, `change-me`, `placeholder`, `local_dev_pw`, `local_development`) are rejected, as are placeholder JWT/ERP keys and placeholder webhook secrets.
- `APP_ENV=prod` forces `DEMO_MODE=false`; `/api/v1/auth/demo-directory`, `/api/v1/auth/demo-token`, `/api/v1/simulator/run` and `POST /api/v1/evals/run` return `404` when demo mode is off.
- Tracing enabled without `LANGSMITH_API_KEY` is rejected.
- `LLM_PROVIDER=azure` requires non-empty `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_API_VERSION`.
- `LANGGRAPH_STRICT_MSGPACK` defaults to `true`; `checkpoint_saver()` refuses to run when it is false and sets `LANGGRAPH_STRICT_MSGPACK=true` with `JsonPlusSerializer(allowed_msgpack_modules=None)`.
- Zero-float invariant: monetary values are decimal strings at every API boundary; floats are rejected in request hashing, idempotency persistence and graph resume.

**Never** grant `reconcileos_app` membership in `reconcileos_owner`/`reconcileos_migrator`/`reconcileos_checkpoint`, any `langgraph_cp` privilege, `CREATE` on `public`, `UPDATE/DELETE` on `audit_events`, or ownership. API startup (`backend/app/main.py` lifespan) runs `verify_app_role_privileges(engine)` to reject unsafe roles and **excess** privileges (wrong user, superuser/`BYPASSRLS`, forbidden role memberships, `langgraph_cp` access, `CREATE` on `public`, excess table/column/sequence privileges, or object ownership) and raises `RuntimeError("Unsafe application database role")` on drift; startup does not check missing required grants or forced RLS. `/readyz` repeats `verify_app_role_privileges` and additionally validates required grants, the Alembic head revision, storage, forced RLS, triggers, installation epoch, and checkpoint schema. `reconcileos_owner` (table owner, with `BYPASSRLS`) and `reconcileos_migrator` (member of `reconcileos_owner`) bypass RLS and must never be used as runtime DSNs.

---

## 2. Local Docker Compose Quickstart

`docker-compose.yml` is explicitly local-only. It starts:

| Service | Behavior |
| :--- | :--- |
| `postgres` | Builds `postgres/` (`pgvector/pgvector:1.0.0-pg16`), runs `postgres/init/01-roles-and-extensions.sh`, healthcheck `pg_isready`, persistent `postgres_data` volume. Not published on host ports. |
| `migrate` | Waits for healthy Postgres; runs `alembic upgrade head && python -m app.db.bootstrap_checkpoints` using migrator and checkpoint-DDL URLs. |
| `seed` | Waits for `migrate` completion; runs `python -m app.services.seed_service` (demo tenants `acme-industrial`, `northstar-medtech`, policies, vendor contracts and 24 embedded clauses). The base file has no Azure env wiring on `seed` (always mock embeddings); use the `docker-compose.azure.yml` override in Section 3.2 to give `seed` and `backend` identical Azure environment variables before enabling `LLM_PROVIDER=azure`. |
| `legacy-erp` | Builds `legacy_erp/`, binds `127.0.0.1:8001`, SQLite state at `/tmp/legacy_erp_state.db` in `legacy_erp_data` volume, health `GET /healthz`. |
| `backend` | Waits for `seed` completion and healthy `legacy-erp`; binds `127.0.0.1:8000`, runtime app/checkpoint URLs, `LLM_PROVIDER=${LLM_PROVIDER:-mock}`, `DEMO_MODE=${DEMO_MODE:-true}`, healthcheck `GET /readyz`. |
| `frontend` | Builds `frontend/` (Vite SPA served by non-root nginx on container port `8080`, build arg `VITE_API_BASE_URL=${VITE_API_BASE_URL:-http://localhost:8000}`), waits for healthy `backend`, binds `127.0.0.1:5173:8080`, healthcheck `GET /healthz`. |

### 2.1 Exact local commands (PowerShell or POSIX shell)

```powershell
# From the repository root
Copy-Item .env.example .env
# Edit .env and set distinct local passwords for POSTGRES_PASSWORD,
# MIGRATOR_DB_PASSWORD, APP_DB_PASSWORD, CHECKPOINT_DB_PASSWORD, and a unique
# JWT_SECRET_KEY. Also update every DSN below so its credential matches:
# DATABASE_URL_APP (APP_DB_PASSWORD), DATABASE_URL_CHECKPOINT
# (CHECKPOINT_DB_PASSWORD), DATABASE_URL_MIGRATOR and
# DATABASE_URL_CHECKPOINT_DDL (MIGRATOR_DB_PASSWORD). Leaving the copied
# .env.example placeholder credentials inside DSNs breaks startup/migration.
# Leave LLM_PROVIDER=mock for the zero-cost offline stack.

docker compose config --quiet
docker compose up --build -d
docker compose ps
```

Wait for `backend` to become healthy (its healthcheck calls `/readyz`, which verifies role privileges, `vector` extension, Alembic revision `0007_protocol_installation`, forced-RLS tables/triggers, the installation epoch, and the `langgraph_cp` checkpoint schema).

```powershell
Invoke-RestMethod http://localhost:8000/healthz
# -> status=ok, service=reconcileos_api
Invoke-RestMethod http://localhost:8000/readyz
# -> status=ready
Invoke-RestMethod http://127.0.0.1:8001/healthz
# -> status=ok, service=legacy_erp
Invoke-RestMethod http://localhost:5173/healthz
# -> ok
```

Useful local probes (demo mode defaults to `true`):

```powershell
# Demo directory and token endpoints
Invoke-RestMethod http://localhost:8000/api/v1/auth/demo-directory
$body = @{ tenant_slug = 'acme-industrial'; role = 'finance_approver' } | ConvertTo-Json
$token = (Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/auth/demo-token -ContentType 'application/json' -Body $body).access_token
Invoke-RestMethod -Uri http://localhost:8000/api/v1/evals/scorecard -Headers @{ Authorization = "Bearer $token" }

# Run a simulator scenario (requires X-Idempotency-Key)
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/simulator/run `
  -Headers @{ Authorization = "Bearer $token"; 'X-Idempotency-Key' = 'local-smoke-1' } `
  -ContentType 'application/json' -Body (@{ scenario_id = 'clean_3way_auto_approve' } | ConvertTo-Json)
```

- Defaults: `LLM_PROVIDER=mock`, `AZURE_OPENAI_MODE=classic`, `LANGGRAPH_STRICT_MSGPACK=true`, `LANGSMITH_TRACING=false`, `LANGCHAIN_TRACING_V2=false`. No external network calls or provider credentials are required.
- The `frontend` service is included in `docker-compose.yml` and serves the built Vite SPA via non-root nginx at `http://localhost:5173` (matching API CORS origins `http://localhost:5173` and `http://127.0.0.1:5173`, with `Access-Control-Expose-Headers: X-Correlation-ID`). For hot-reload local development against the Compose backend, first run `docker compose stop frontend` to free port `5173` while keeping `backend` running, then run `npm --prefix frontend run dev` (Vite binds `http://localhost:5173`, matching the API CORS allowlist).
- Logs / teardown:

```powershell
docker compose logs -f backend migrate seed legacy-erp
docker compose down -v   # removes local postgres_data and legacy_erp_data volumes
```

- **Password rotation and DSN consistency:** changing `POSTGRES_PASSWORD`, `MIGRATOR_DB_PASSWORD`, `APP_DB_PASSWORD`, or `CHECKPOINT_DB_PASSWORD` in `.env` also requires updating every matching DSN variable in the same edit — `APP_DB_PASSWORD` inside `DATABASE_URL_APP`, `CHECKPOINT_DB_PASSWORD` inside `DATABASE_URL_CHECKPOINT`, and `MIGRATOR_DB_PASSWORD` inside both `DATABASE_URL_MIGRATOR` and `DATABASE_URL_CHECKPOINT_DDL` (or removing the `DATABASE_URL_*` lines so Compose constructs DSNs from the password variables). Leaving `.env.example` placeholder credentials (or stale passwords) inside DSNs breaks startup/migration even when the password variables are updated. On an existing local volume the init script does not re-run, so also apply explicit `ALTER ROLE ... PASSWORD` as the bootstrap superuser, or reset with `docker compose down -v` and recreate `.env` consistently.

---

## 3. Azure AI / Foundry Onboarding

ReconcileOS calls Azure only when `LLM_PROVIDER=azure`; otherwise `MockLLMProvider` and deterministic `MockEmbeddingProvider` are used. The Azure adapter supports two endpoint modes and two authentication modes.

### 3.1 Environment variables

| Variable | Value / default | Purpose |
| :--- | :--- | :--- |
| `LLM_PROVIDER` | `mock` or `azure` | Selects `AzureResolutionLLMProvider` (and `AzureEmbeddingProvider`) when `azure` |
| `AZURE_OPENAI_MODE` | `classic` (default) or `foundry_v1` | SDK path: `AzureChatOpenAI` vs `AsyncOpenAI` `/openai/v1/` |
| `AZURE_OPENAI_ENDPOINT` | `https://<resource>.openai.azure.com/` or Foundry endpoint | Required when `LLM_PROVIDER=azure` |
| `AZURE_OPENAI_API_VERSION` | `2024-10-21` default | **Required non-blank for both `classic` and `foundry_v1`** (`backend/app/config.py`); mapped to SDK `api_version` in `classic` and not sent as an `api-version` query parameter in `foundry_v1` |
| `AZURE_OPENAI_DEPLOYMENT` | `gpt-4o-mini` default | Chat deployment name |
| `AZURE_OPENAI_EMBEDDING_DEPLOYMENT` | `text-embedding-3-small` default | Embedding deployment; requests `dimensions=384` to match `vector(384)` |
| `AZURE_OPENAI_API_KEY` | Secret | Key auth when Workload Identity is off |
| `AZURE_USE_WORKLOAD_IDENTITY` | `false` default | `true` uses `DefaultAzureCredential` + bearer token provider for `https://cognitiveservices.azure.com/.default` |
| `LANGSMITH_TRACING` | `false` default | Opt-in hosted trace metadata |
| `LANGCHAIN_TRACING_V2` | `false` default (pinned) | Keep `false`; `tracing.py` forces global SDK tracing off |
| `LANGSMITH_API_KEY` | Optional Secret | Required if either tracing flag is `true` |
| `LANGSMITH_PROJECT` | `reconcileos-fde` default | Hosted trace project tag |

### 3.2 Mode selection

- **`classic`**: `AzureResolutionLLMProvider` builds `AzureChatOpenAI(azure_endpoint=..., api_version=AZURE_OPENAI_API_VERSION, azure_deployment=AZURE_OPENAI_DEPLOYMENT)`. It uses `azure_ad_async_token_provider` when Workload Identity is enabled, otherwise `api_key`. Structured proposals use `with_structured_output(ResolutionProposal)`.
- **`foundry_v1`**: builds `AsyncOpenAI(base_url=_foundry_url(endpoint), api_key=credential or AZURE_OPENAI_API_KEY)`. `_foundry_url` normalizes the base URL to end in `/openai/v1/` (appending `/openai/v1/` unless the endpoint already ends there). Structured proposals use `beta.chat.completions.parse(..., response_format=ResolutionProposal)` with `model=AZURE_OPENAI_DEPLOYMENT`. No Azure `api-version` query parameter is used (the configured `AZURE_OPENAI_API_VERSION` is still required non-blank by settings validation).
- **Workload Identity (`AZURE_USE_WORKLOAD_IDENTITY=true`)**: builds `DefaultAzureCredential` and a `get_bearer_token_provider` with scope `https://cognitiveservices.azure.com/.default`. On AKS, configure Entra Workload Identity: user-assigned managed identity/client ID, federated identity credential bound to the Kubernetes API service account, and the integrated Helm chart values (`deploy/helm/reconcileos/`, revision `5fd5067`, reviewed at `d6337cf`):
  - `azure.workloadIdentity.enabled=true`, with `azure.workloadIdentity.clientId` set to the user-assigned managed identity client ID (non-blank required when enabled)
  - chart renders `azure.workload.identity/client-id` on the API `ServiceAccount` (`serviceAccount.api`, default `<fullname>-api`), adds pod label `azure.workload.identity/use: "true"`, and sets `automountServiceAccountToken: true` for API pods
  - the migrator `ServiceAccount` (`serviceAccount.migrator`, default `<fullname>-migrator`) always has `automountServiceAccountToken: false` and no Workload Identity annotation; migrations use `DATABASE_URL_MIGRATOR`/`DATABASE_URL_CHECKPOINT_DDL` only
  - when Workload Identity is disabled the chart mounts `AZURE_OPENAI_API_KEY` as an optional `secretKeyRef` from `secrets.runtimeExistingSecret` (key `secrets.azureOpenAiApiKey`, default `AZURE_OPENAI_API_KEY`); when enabled that env var is omitted, so leave `AZURE_OPENAI_API_KEY` unset/empty.
- **Workload Identity egress and token-acquisition check:** Workload Identity token exchange requires API pods to reach the Microsoft Entra ID authority, `https://login.microsoftonline.com` (or the sovereign cloud equivalent such as `https://login.microsoftonline.us` for Azure Government or `https://login.partner.microsoftonline.cn` for Azure China), or to exchange tokens through the cluster's configured AKS identity-binding egress proxy. This token-exchange egress must be included in the controlled API outbound egress path alongside Azure OpenAI/Foundry and optional LangSmith (section 4.4). Verify token acquisition non-destructively from a running API pod (only meaningful when `azure.workloadIdentity.enabled=true`):
  ```powershell
  kubectl -n reconcileos exec deploy/<fullname>-api -- python -c "from azure.identity import DefaultAzureCredential; t = DefaultAzureCredential().get_token('https://cognitiveservices.azure.com/.default'); print('token_acquired', bool(t.token), t.expires_on)"
  ```
  Expected: exit `0` and `token_acquired True <expires_on>`; the token value itself is never printed and no Azure OpenAI/Foundry data-plane request is made. A timeout or credential error indicates blocked egress to the Entra authority/identity-binding proxy, or a missing/mismatched federated identity credential, ServiceAccount annotation, pod label, or `azure.workloadIdentity.clientId`.
- **Embeddings**: when `LLM_PROVIDER=azure`, contract seeding and retrieval use `AzureEmbeddingProvider` with the same endpoint/mode/auth selection and request `dimensions=384`. Confirm the deployed embedding model supports 384-dimension output; invalid dimensions/NaN/zero vectors fail closed with `ValueError`.
- **Docker Compose `seed` embedding consistency:** `docker-compose.yml`'s `seed` service omits `LLM_PROVIDER` and all `AZURE_*` environment variables, so the base file always seeds with mock embeddings while `backend` can be switched to `LLM_PROVIDER=azure`. Do not rely on ad-hoc inline `docker compose run` environment-variable flags (shell variables can be unset or empty and the next `up` reverts `seed` to mock). Create a local-only override file `docker-compose.azure.yml` (never commit real credentials) that sets identical `LLM_PROVIDER` and `AZURE_OPENAI_*`/auth variables on BOTH `seed` and `backend`, reading values from `.env` via Compose interpolation:

```yaml
# docker-compose.azure.yml — local-only override; never commit real credentials
services:
  seed:
    environment:
      LLM_PROVIDER: ${LLM_PROVIDER:-azure}
      AZURE_OPENAI_MODE: ${AZURE_OPENAI_MODE:-classic}
      AZURE_OPENAI_ENDPOINT: ${AZURE_OPENAI_ENDPOINT:?set AZURE_OPENAI_ENDPOINT in .env}
      AZURE_OPENAI_API_VERSION: ${AZURE_OPENAI_API_VERSION:-2024-10-21}
      AZURE_OPENAI_DEPLOYMENT: ${AZURE_OPENAI_DEPLOYMENT:-gpt-4o-mini}
      AZURE_OPENAI_EMBEDDING_DEPLOYMENT: ${AZURE_OPENAI_EMBEDDING_DEPLOYMENT:-text-embedding-3-small}
      AZURE_OPENAI_API_KEY: ${AZURE_OPENAI_API_KEY:-}
      AZURE_USE_WORKLOAD_IDENTITY: ${AZURE_USE_WORKLOAD_IDENTITY:-false}
  backend:
    environment:
      LLM_PROVIDER: ${LLM_PROVIDER:-azure}
      AZURE_OPENAI_MODE: ${AZURE_OPENAI_MODE:-classic}
      AZURE_OPENAI_ENDPOINT: ${AZURE_OPENAI_ENDPOINT:?set AZURE_OPENAI_ENDPOINT in .env}
      AZURE_OPENAI_API_VERSION: ${AZURE_OPENAI_API_VERSION:-2024-10-21}
      AZURE_OPENAI_DEPLOYMENT: ${AZURE_OPENAI_DEPLOYMENT:-gpt-4o-mini}
      AZURE_OPENAI_EMBEDDING_DEPLOYMENT: ${AZURE_OPENAI_EMBEDDING_DEPLOYMENT:-text-embedding-3-small}
      AZURE_OPENAI_API_KEY: ${AZURE_OPENAI_API_KEY:-}
      AZURE_USE_WORKLOAD_IDENTITY: ${AZURE_USE_WORKLOAD_IDENTITY:-false}
```

Set `LLM_PROVIDER=azure` and a non-empty `AZURE_OPENAI_ENDPOINT` (plus mode, deployments, and either `AZURE_OPENAI_API_KEY` or `AZURE_USE_WORKLOAD_IDENTITY=true`) in `.env`, then validate, reseed contract embeddings, and start the stack with the same override:

```powershell
# From the repository root with .env holding LLM_PROVIDER=azure and AZURE_OPENAI_* values
docker compose -f docker-compose.yml -f docker-compose.azure.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.azure.yml run --rm seed
docker compose -f docker-compose.yml -f docker-compose.azure.yml up -d
```

Never query Azure query embeddings against mock-seeded contract vectors — the embedding spaces are incompatible; reset/reseed the local data with the same Azure configuration used by `backend`.
- **Safety**: non-`CLEAN` cases never reach Azure; provider input and prompt are scanned again by `scan_untrusted_text` and blocked if flagged. Deterministic policy remains authoritative; model choice cannot change auto-approval decisions.
- **LangSmith opt-in**: set `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY`, and optionally `LANGSMITH_PROJECT`. `configure_langsmith_env()` always forces `LANGCHAIN_TRACING_V2=false` and `LANGSMITH_TRACING=false` in the process environment, creates a client with `hide_inputs=True`, `hide_outputs=True`, `hide_metadata=True`, redaction anonymizer, and scrubs run ops; only explicit masked graph contexts (`graph_trace_context()`) trace. Local `timeline_events` are always recorded in case data regardless of LangSmith.

### 3.3 Smoke verification after enabling Azure

```powershell
# With .env set to LLM_PROVIDER=azure and AZURE_OPENAI_* values, use the
# docker-compose.azure.yml override from Section 3.2 so seed and backend share
# identical Azure env vars; reseed contract embeddings before exercising Azure
# retrieval/proposals and never mix mock-seeded vectors with Azure queries.
docker compose -f docker-compose.yml -f docker-compose.azure.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.azure.yml run --rm seed
docker compose -f docker-compose.yml -f docker-compose.azure.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.azure.yml exec backend python -c "from app.config import get_settings; s=get_settings(); print(s.llm_provider, s.azure_openai_mode, s.azure_openai_endpoint, bool(s.azure_use_workload_identity))"
# /readyz does not call Azure; verify the provider path via a simulator run in a non-prod demo environment
Invoke-RestMethod http://localhost:8000/readyz
```

---

## 4. Kubernetes / Helm Production Deployment

The Helm v2 chart lives at `deploy/helm/reconcileos/` (integrated chart revision `5fd5067`, reviewed at `d6337cf`: `Chart.yaml`, `values.yaml`, `values.schema.json`, `templates/_helpers.tpl`, `api-deployment.yaml`, `api-service.yaml`, `erp-deployment.yaml`, `erp-pvc.yaml`, `erp-service.yaml`, `frontend-deployment.yaml`, `frontend-service.yaml`, `serviceaccount.yaml`, `migration-job.yaml`, `networkpolicy.yaml`, `postgres-statefulset.yaml`, `postgres-service.yaml`, `postgres-init-configmap.yaml`). Production defaults to **external PostgreSQL 16 + pgvector**; bundled Postgres is an explicit dev/demo toggle. The chart renders no credential values, validates resolved Secret/ServiceAccount names as Kubernetes DNS-1123 subdomain names (maximum 253 characters) and quotes every emitted reference.

### 4.1 Chart defaults and values

| Area | Values | Notes |
| :--- | :--- | :--- |
| Database mode (mutually exclusive) | Production default `externalDatabase.enabled=true`, `externalDatabase.port=5432`; `bundledPostgres.enabled=false` default. Bundled dev toggle: `bundledPostgres.enabled=true`, `bundledPostgres.database=reconcileos`, `bundledPostgres.image="pgvector/pgvector:1.0.0-pg16"`, `bundledPostgres.storageSize=10Gi`, `bundledPostgres.storageClassName=""` | Exactly one of `externalDatabase.enabled` / `bundledPostgres.enabled` must be `true` (schema and `_helpers.tpl` enforce it). External connection DSNs live in Secrets; `externalDatabase.port` is wired into NetworkPolicy egress. Bundled mode is a single-replica StatefulSet `<fullname>-postgres`, not HA production. |
| Runtime Secret | `secrets.runtimeExistingSecret` (default `reconcileos-runtime-secrets`), pre-created out-of-band. Key names configurable: `secrets.runtimeDatabaseUrlKey=DATABASE_URL_APP`, `secrets.checkpointDatabaseUrlKey=DATABASE_URL_CHECKPOINT`, `secrets.jwtSecretKey=JWT_SECRET_KEY`, `secrets.legacyErpApiKey=LEGACY_ERP_API_KEY`, optional `secrets.azureOpenAiApiKey=AZURE_OPENAI_API_KEY`, optional `secrets.langsmithApiKey=LANGSMITH_API_KEY` (required when `langsmith.tracing=true`), optional `webhooks.tenantSecretsKey=WEBHOOK_TENANT_SECRETS` and `webhooks.supplierAttestingTenantIdsKey=WEBHOOK_SUPPLIER_ATTESTING_TENANT_IDS` (when `webhooks.enabled=true`) | Mounted into API/ERP pods as `secretKeyRef` only; webhook keys are optional `secretKeyRef`s when `webhooks.enabled=true`; `LANGSMITH_API_KEY` is a required `secretKeyRef` when `langsmith.tracing=true` and omitted otherwise |
| Migrator Secret | `secrets.migratorExistingSecret` (default `reconcileos-migrator-secrets`), pre-created out-of-band. Keys `secrets.migratorDatabaseUrlKey=DATABASE_URL_MIGRATOR`, `secrets.checkpointDdlDatabaseUrlKey=DATABASE_URL_CHECKPOINT_DDL`, plus bundled PostgreSQL bootstrap keys `secrets.postgresPasswordKey=POSTGRES_PASSWORD`, `secrets.migratorPasswordKey=MIGRATOR_DB_PASSWORD`, `secrets.appPasswordKey=APP_DB_PASSWORD`, `secrets.checkpointPasswordKey=CHECKPOINT_DB_PASSWORD` | Migration Job reads only `DATABASE_URL_MIGRATOR` and `DATABASE_URL_CHECKPOINT_DDL` (plus `APP_ENV` and `LANGGRAPH_STRICT_MSGPACK`); bootstrap password keys are read only by the bundled Postgres StatefulSet. Runtime Secret and migrator Secret names must differ. Key-name validation blocks all eight runtime key names (`DATABASE_URL_APP`, `DATABASE_URL_CHECKPOINT`, `JWT_SECRET_KEY`, `LEGACY_ERP_API_KEY`, `AZURE_OPENAI_API_KEY`, `LANGSMITH_API_KEY`, `WEBHOOK_TENANT_SECRETS`, `WEBHOOK_SUPPLIER_ATTESTING_TENANT_IDS`) from matching any of the six migrator/bootstrap key settings (`DATABASE_URL_MIGRATOR`, `DATABASE_URL_CHECKPOINT_DDL`, `POSTGRES_PASSWORD`, `MIGRATOR_DB_PASSWORD`, `APP_DB_PASSWORD`, `CHECKPOINT_DB_PASSWORD`) or their literal names. |
| ServiceAccounts | `serviceAccount.api` (`create=true`, `name=""` -> `<fullname>-api`, `annotations={}`) for API pods; `serviceAccount.migrator` (`create=true`, `name=""` -> `<fullname>-migrator`, `annotations={}`) for the migration Job. Resolved names must differ and be valid DNS-1123 subdomain names (max 253 chars) | API SA supports AKS Workload Identity via `azure.workloadIdentity.enabled=true` + non-blank `azure.workloadIdentity.clientId` (`azure.workload.identity/client-id` annotation; API `automountServiceAccountToken` follows the enabled flag). Migrator SA always sets `automountServiceAccountToken: false`; in external DB mode it is created by a `-10` pre-install/pre-upgrade hook (`helm.sh/hook`, `helm.sh/hook-weight: "-10"`, `helm.sh/hook-delete-policy: before-hook-creation`) so it exists before the `-5` migration hook. |
| Migration Job | `templates/migration-job.yaml`; name `<fullname>-migrate`, `backoffLimit: 2`, `activeDeadlineSeconds: 600`, `restartPolicy: OnFailure`, migrator SA, `automountServiceAccountToken: false`. Runs `alembic upgrade head` then `python -m app.db.bootstrap_checkpoints` | External DB: `pre-install,pre-upgrade` hook at `helm.sh/hook-weight: "-5"` with delete policy `before-hook-creation,hook-succeeded` (deleted on success). Bundled PG: ordinary first-install Job with a 30×2s PostgreSQL `SELECT 1` readiness retry loop before migrations; on upgrade it becomes a `pre-upgrade` hook at weight `-5` with `before-hook-creation,hook-succeeded`. |
| App config | `appEnv=prod`, `demoMode=false`, `langgraph.strictMsgpack=true` (must be true), `llm.provider=mock` (or `azure`), `azure.mode=classic` (or `foundry_v1`), `azure.endpoint=""`, `azure.apiVersion="2024-10-21"`, `azure.deployment="gpt-4o-mini"`, `azure.embeddingDeployment="text-embedding-3-small"`, `azure.workloadIdentity.enabled=false`, `azure.workloadIdentity.clientId=""`, `langsmith.tracing=false`, `langsmith.project="reconcileos-fde"`, `webhooks.enabled=false`, `jwt.issuer="reconcileos"`, `jwt.audience="reconcileos-api"`, `jwt.expireMinutes=120` | When `appEnv=prod`, `demoMode` must be `false` and `erp.persistence.enabled` must be `true`. When `llm.provider=azure`, both `azure.endpoint` and `azure.apiVersion` must be non-blank for `classic` AND `foundry_v1`: `values.schema.json` enforces `definitions.nonBlankString` (pure-ASCII JSON pattern using `\uXXXX` escapes that requires at least one character outside all 25 Unicode `White_Space` code points, portable across Go RE2 / Python `re` / JS ECMA-262), and the template helper additionally rejects all-whitespace values via `trim`. `LANGCHAIN_TRACING_V2` is always rendered as `"false"`; `langsmith.tracing=true` requires non-blank `secrets.langsmithApiKey` and mounts `LANGSMITH_API_KEY` with `optional: false`. `webhooks.enabled=true` wires optional `WEBHOOK_TENANT_SECRETS`/`WEBHOOK_SUPPLIER_ATTESTING_TENANT_IDS` secret refs from the runtime Secret. |
| Workloads / probes | `replicaCount.api=2`, `replicaCount.erp=1` (enforced exactly `1`), `replicaCount.frontend=2`; API probes `/healthz` (liveness) and `/readyz` (readiness) on port `8000`; frontend probes `/` on port `8080`; ERP probes `/healthz` on port `8001` | ERP Deployment uses strategy `Recreate` and persists SQLite state on PVC `<fullname>-erp-state` at `/var/lib/legacy-erp`: `erp.persistence.enabled=true` is required when `appEnv=prod`, `erp.persistence.size="1Gi"`, `erp.persistence.storageClassName=""`, `erp.persistence.accessModes=["ReadWriteOnce"]`. `automountServiceAccountToken: false` for ERP/frontend. API, ERP, migration Job, and frontend pods enforce full non-root / read-only-root / drop-all hardening: non-root (`runAsUser`/`runAsGroup` `10001` for API/ERP/migration with `security.fsGroup=10001`; frontend `101`), read-only root filesystem, `allowPrivilegeEscalation: false`, all Linux capabilities dropped, and seccomp `RuntimeDefault`. Bundled PostgreSQL (`templates/postgres-statefulset.yaml`, dev/demo only) declares only pod `fsGroup` (`security.fsGroup`, default `10001`) and `RuntimeDefault` seccomp, with its documented dev-only root-entrypoint exception so the pgvector image can initialize the data directory; the container-level hardening above does not apply to it. |
| NetworkPolicy | `networkPolicy.enabled=true`; default-deny ingress/egress, DNS selectors, ingress selectors, external DB CIDRs, Azure HTTPS CIDRs | Defaults and operator requirements are detailed in section 4.4. |

### 4.2 Preparing secrets

Create the release namespace and the two distinct Kubernetes Secrets in it from your secret manager or environment, never from committed files. Example shape (values supplied from environment variables; the chart's defaults expect these exact Secret names and key names):

```bash
kubectl create namespace reconcileos
kubectl -n reconcileos create secret generic reconcileos-runtime-secrets \
  --from-literal=DATABASE_URL_APP="$DATABASE_URL_APP" \
  --from-literal=DATABASE_URL_CHECKPOINT="$DATABASE_URL_CHECKPOINT" \
  --from-literal=JWT_SECRET_KEY="$JWT_SECRET_KEY" \
  --from-literal=LEGACY_ERP_API_KEY="$LEGACY_ERP_API_KEY"
# Optional runtime keys (add only what you use):
#   --from-literal=AZURE_OPENAI_API_KEY="$AZURE_OPENAI_API_KEY"   (unless Workload Identity)
#   --from-literal=LANGSMITH_API_KEY="$LANGSMITH_API_KEY"         (required when langsmith.tracing=true)
#   --from-literal=WEBHOOK_TENANT_SECRETS="$WEBHOOK_TENANT_SECRETS"
#   --from-literal=WEBHOOK_SUPPLIER_ATTESTING_TENANT_IDS="$WEBHOOK_SUPPLIER_ATTESTING_TENANT_IDS"
#   (the two webhook keys are optional secretKeyRefs when webhooks.enabled=true)

kubectl -n reconcileos create secret generic reconcileos-migrator-secrets \
  --from-literal=DATABASE_URL_MIGRATOR="$DATABASE_URL_MIGRATOR" \
  --from-literal=DATABASE_URL_CHECKPOINT_DDL="$DATABASE_URL_CHECKPOINT_DDL"
# Bundled PostgreSQL dev mode (bundledPostgres.enabled=true) also reads these
# bootstrap keys from the SAME migrator Secret; never place them in the
# runtime Secret:
#   --from-literal=POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
#   --from-literal=MIGRATOR_DB_PASSWORD="$MIGRATOR_DB_PASSWORD" \
#   --from-literal=APP_DB_PASSWORD="$APP_DB_PASSWORD" \
#   --from-literal=CHECKPOINT_DB_PASSWORD="$CHECKPOINT_DB_PASSWORD"
```

Use different valid DNS-1123 subdomain names (max 253 characters) for the runtime Secret, migrator Secret, API ServiceAccount, and migrator ServiceAccount; the chart rejects equality or invalid names. The runtime Secret never needs migrator DDL keys or bootstrap password keys, and the migrator Secret never needs runtime keys.

### 4.3 Install / upgrade

```bash
helm lint deploy/helm/reconcileos
helm template reconcileos deploy/helm/reconcileos \
  --set secrets.runtimeExistingSecret=reconcileos-runtime-secrets \
  --set secrets.migratorExistingSecret=reconcileos-migrator-secrets >/dev/null
```

Provide a `values.prod.yaml` override for the customer environment (illustrative shape; no plaintext credentials):

```yaml
# values.prod.yaml — defaults shown explicitly where operators normally override
externalDatabase:
  enabled: true
  port: 5432
bundledPostgres:
  enabled: false
appEnv: prod
demoMode: false
langgraph:
  strictMsgpack: true
llm:
  provider: mock          # or azure with non-blank azure.endpoint and azure.apiVersion
networkPolicy:
  enabled: true
  ingressNamespaceSelector:
    matchLabels:
      kubernetes.io/metadata.name: ingress-nginx
  externalDatabaseCidrs:
    - 10.42.0.10/32       # replace with the customer PostgreSQL CIDR(s); /1-/32 only
```

```bash
helm upgrade --install reconcileos deploy/helm/reconcileos -n reconcileos \
  -f values.prod.yaml --timeout 15m
```

- Prepare an external PostgreSQL 16 database with the `vector` extension and the four roles from section 1.2 before first install. The migration Job needs network access to PostgreSQL from the cluster; `/readyz` on API pods returns `503` until migration + checkpoint bootstrap complete. The runtime Secret and migrator Secret must exist before install/upgrade (the migrator ServiceAccount and egress NetworkPolicy are created by `-10` pre-install/pre-upgrade hooks so the `-5` migration Job has its identity and egress rules).
- For a `bundledPostgres.enabled=true` dev install, the migration Job is an ordinary Job on first install (it waits for PostgreSQL with the bounded 30×2s retry loop) and becomes a `pre-upgrade` hook at weight `-5` on upgrades. Do not use bundled Postgres for production HA/RPO requirements.
- **Helm timeout and hook completion semantics:** pass `--timeout 15m` (as shown above). The migration Job has `activeDeadlineSeconds: 600` (10 minutes), so Helm's default `5m` timeout can abort a still-running migration before the Job's own deadline; `15m` covers the 600s Job deadline plus pod scheduling, image-pull, and startup overhead. Helm blocks on `pre-install`/`pre-upgrade` hooks before updating release resources; exit `0` confirms both the `pre-install`/`pre-upgrade` hooks and the release resource updates succeeded. A non-zero Helm exit does **not** by itself establish hook failure, because release resource updates (or post-hook steps) can fail after the `pre-install`/`pre-upgrade` migration hooks already succeeded. Before retrying a failed `helm upgrade --install`, operators MUST inspect the Helm error output/diagnostics (and any remaining hook Job/pod events or logs) and run the read-only schema check (`python -m alembic current` using `DATABASE_URL_MIGRATOR`) to confirm whether the migration already completed. In external DB mode (and on bundled upgrades) the migration Job is a hook with `helm.sh/hook-delete-policy: before-hook-creation,hook-succeeded`, so Kubernetes deletes the completed hook Job and its pod on success; `helm status`/`helm history` do not retroactively report deleted hook Job pods. Collect logs only while the hook Job still exists (`kubectl -n reconcileos logs job/<fullname>-migrate` or `kubectl -n reconcileos get pods -l app.kubernetes.io/component=migration`); the Job's absence after a successful Helm exit is expected.
- **Ordinary bundled first-install Job:** when `bundledPostgres.enabled=true` on a first install the migration Job is an ordinary Job, not a hook; wait for it specifically with `kubectl wait --for=condition=complete job/<fullname>-migrate --timeout=12m` (add `-n reconcileos`; `backoffLimit: 2`, `activeDeadlineSeconds: 600`; `12m` covers the Job deadline plus startup overhead). Do not use `kubectl rollout status` against a Job; it is not appropriate for Jobs and can misreport completion.
- **Deployment readiness and schema revision:** confirm API deployment readiness directly: port-forward `svc/<fullname>-api` (`8000:8000`) or probe through ingress; `GET /healthz` must return HTTP `200 {"status":"ok","service":"reconcileos_api"}` and `GET /readyz` must return HTTP `200 {"status":"ready"}`. Readiness `503` keeps API pods out of Service endpoints until schema/role/checkpoint checks pass. Confirm the schema revision with the read-only command `python -m alembic current` from `backend/` using `DATABASE_URL_MIGRATOR`; it must report `0007_protocol_installation (head)`. Also confirm `GET /api/v1/cases` (authenticated) or a read-only tenant smoke check succeeds.

### 4.4 NetworkPolicy defaults and operator requirements

`networkPolicy.enabled=true` renders `<fullname>-default-deny` selecting all release pods with `policyTypes: [Ingress, Egress]`, so **both ingress and egress are denied by default** unless explicitly allowed below.

- **Selectors (must be non-empty; template/helper validation fails otherwise):**
  - `networkPolicy.ingressNamespaceSelector` defaults to `matchLabels: {kubernetes.io/metadata.name: ingress-nginx}`. It permits ingress to frontend pods on TCP `8080` and to API pods on TCP `8000`. **Operators must set it to match the cluster's actual ingress controller namespace** (for example a different controller namespace label value).
  - `networkPolicy.dnsNamespaceSelector` defaults to `matchLabels: {kubernetes.io/metadata.name: kube-system}` and `networkPolicy.dnsPodSelector` defaults to `matchLabels: {k8s-app: kube-dns}`. These govern DNS egress (UDP/TCP `53`) from release pods and for the external migrator hook. Update both if the cluster runs DNS with different namespace/pod labels.
- **Rendered allowed paths:**
  - DNS egress (UDP/TCP `53`) to the configured DNS namespace/pod selector for release pods; ingress to frontend (TCP `8080` from the ingress namespace selector) and API (TCP `8000` from release frontend pods and from the ingress namespace selector); frontend egress to API pods on TCP `8000`; API egress to ERP pods on TCP `8001`; and optional Azure/LangSmith HTTPS egress governed by `networkPolicy.azureEgressCidrs`. When `azure.workloadIdentity.enabled=true`, the controlled API outbound egress path must also include Microsoft Entra ID token-exchange egress: `login.microsoftonline.com` (or the sovereign cloud equivalent such as `login.microsoftonline.us` or `login.partner.microsoftonline.cn`) or the cluster's configured AKS identity-binding egress proxy.
  - `networkPolicy.azureEgressCidrs` defaults to `[]`. When non-empty, API pods may reach those IPv4 CIDRs on TCP `443` (entries must be `/1`–`/32`; all IPv4 `/0` prefixes are rejected). Standard Kubernetes `NetworkPolicy` has no portable FQDN rule: operators must either list the Azure OpenAI / Foundry, optional LangSmith, and (when Workload Identity is enabled) Microsoft Entra ID authority (`login.microsoftonline.com` or sovereign cloud equivalent) or AKS identity-binding proxy egress CIDRs here, enforce FQDN policy with a supported CNI (for example Cilium), or route API egress through a controlled egress proxy/firewall with cluster-level controls that covers Azure OpenAI/Foundry, Entra ID token exchange, and optional LangSmith. Do not open broad `443` egress. Verify pod token acquisition with the non-destructive check in section 3.2.
  - **External DB mode** (`externalDatabase.enabled=true`, default): the ordinary NetworkPolicy `<fullname>-allow-data-egress-postgres` selects **API pods only** and allows TCP `externalDatabase.port` (default `5432`) to `networkPolicy.externalDatabaseCidrs` (default `["10.0.0.0/8"]`; must be non-empty when `externalDatabase.enabled` and `networkPolicy.enabled`). Every entry must be an IPv4 CIDR with a `/1`–`/32` prefix; all IPv4 `/0` prefixes (including non-canonical forms) are rejected by the schema and helper. **Operators must tighten `externalDatabaseCidrs` to the customer PostgreSQL CIDR(s)** rather than leaving the broad `10.0.0.0/8` default. External migrator egress is governed **exclusively** by the `-10` pre-install/pre-upgrade hook NetworkPolicy `<fullname>-allow-migrator-egress` (`helm.sh/hook: pre-install,pre-upgrade`, `helm.sh/hook-weight: "-10"`, `helm.sh/hook-delete-policy: before-hook-creation`), which selects migration pods and permits DNS UDP/TCP `53` and TCP `externalDatabase.port` to `externalDatabaseCidrs`; the ordinary DB egress policy does not select migration pods in external mode.
  - **Bundled PostgreSQL mode** (`bundledPostgres.enabled=true`): `<fullname>-allow-data-egress-postgres` selects both `api` and `migration` pods and allows TCP `5432` to bundled `postgres` pods; `<fullname>-allow-api-migration-to-postgres` allows ingress to `postgres` pods on TCP `5432` from `api` and `migration` pods. The external migrator hook policy is not rendered in this mode.
- NetworkPolicy enforcement depends on a CNI that implements NetworkPolicy (and cluster-level firewall/NSG rules where applicable); confirm the cluster CNI enforces these policies before relying on them.

---

## 5. Verification Gates

Run these in development/CI after every change and before promoting an image or chart.

> **WARNING — destructive integration tests:** `backend/tests/test_protocol_installation.py` and the other PostgreSQL-backed integration tests mutate database privileges, delete the installation epoch, and execute real `alembic downgrade`/`upgrade` (and other out-of-band DDL/grants). **They MUST run only against disposable isolated PostgreSQL 16 databases created for testing — NEVER against a customer, staging, production, or any deployment database.** Running them against a deployment database corrupts its role grants, epoch, and schema. Customer/deployment verification must use only the read-only SQL and HTTP checks in sections 4.3, 6.3, 6.4, and 6.5.

PostgreSQL-backed tests require a **disposable isolated** PostgreSQL 16 + `vector` database and the three DSNs (`DATABASE_URL_APP`, `DATABASE_URL_MIGRATOR`, `DATABASE_URL_CHECKPOINT`); without them integration tests skip.

### 5.1 Static analysis

```bash
# Repository root, Python 3.12 environment with backend dev extras
ruff check backend legacy_erp

# Run mypy separately per service (both use a top-level `app` package)
(cd backend && python -m mypy --strict app)
(cd legacy_erp && python -m mypy --strict app)
```

### 5.2 Migrations and checkpoint bootstrap

From `backend/`, with the migrator environment loaded (`APP_ENV`, `DATABASE_URL_MIGRATOR`, `DATABASE_URL_CHECKPOINT_DDL`):

```bash
python -m alembic upgrade head
python -m app.db.bootstrap_checkpoints
python -m alembic check
# Confirm current revision is 0007_protocol_installation
python -m alembic current
```

`alembic upgrade head` applies `0001_initial_schema_rls` -> `0002_attempt_generation` -> `0003_policy_invariants` -> `0004_erp_intent_owners` -> `0005_erp_intent_boundary` -> `0006_erp_writer_protocol` -> `0007_protocol_installation`. `bootstrap_checkpoints` runs `AsyncPostgresSaver.setup()` as `reconcileos_owner` and grants `langgraph_cp` privileges to `reconcileos_checkpoint`. `alembic check` must report no new upgrade operations.

### 5.3 PG16 RLS, protocol and Golden Eval Gate (disposable isolated PostgreSQL only)

```bash
# WARNING: Run ONLY against a throwaway disposable PostgreSQL 16 + vector
# database (never a customer/deployment database). These integration tests
# mutate privileges, delete protocol_installation.epoch, and execute real
# downgrade/upgrade migrations.

# Full backend suite (unit + live PostgreSQL 16 integration)
pytest backend/tests -v

# Focused security gates (destructive: disposable isolated database only)
pytest backend/tests/test_rls_isolation.py backend/tests/test_protocol_installation.py -v
pytest backend/tests/evals/test_golden_evals.py -v
pytest legacy_erp/tests -v

# Frontend and Compose checks
npm --prefix frontend run typecheck
npm --prefix frontend run build
docker compose config --quiet

# Helm chart checks
helm lint deploy/helm/reconcileos
```

Required outcomes:

- `test_rls_isolation.py::test_tenant_isolation_pool_and_privileges` passes on a disposable database (pooled tenant isolation, unset context -> 0 rows, cross-tenant `INSERT` and append-only audit mutations -> `SQLSTATE 42501`, checkpoint role denied `public`; an `UPDATE` targeting only RLS-invisible rows can affect `0` rows without `42501`).
- `test_protocol_installation.py` passes on a disposable database (role drift denied at startup/readiness, app SELECT-only epoch, downgrade/upgrade fresh epoch, concurrent lock ordering). Never run this test against a deployment or customer database.
- `test_golden_evals.py` passes: `16/16`, `unsafe_eligible_cases = 13`, `false_approvals = 0`, status `PASS`.
- `GET /readyz` returns `200 {"status":"ready"}` on the running API; `GET /healthz` returns `200 {"status":"ok","service":"reconcileos_api"}`.

---

## 6. Incident Playbooks

### 6.1 ERP `503` burst & `ERP_OUTCOME_UNKNOWN` / `WEBHOOK_OUTCOME_UNKNOWN` late-receipt reconciliation

**Symptoms**

- Webhook `POST /api/v1/webhooks/erp/invoice`: an initial request whose ERP posting is ambiguous or fails after ERP activity returns `504 ERP_OUTCOME_UNKNOWN` (with `{idempotency_key, erp_idempotency_key, case_id}`), and an ERP read retry exhaustion returns `502 ERP_UNAVAILABLE`. Replaying an unresolved previous webhook attempt can return `504 WEBHOOK_OUTCOME_UNKNOWN` with `{idempotency_key}` or `{case_id, erp_idempotency_key}` instead.
- Decision `POST /api/v1/cases/{case_id}/decisions`: ambiguous/failed ERP write-back returns `504 ERP_OUTCOME_UNKNOWN` with `{idempotency_key, erp_idempotency_key, case_id}`; a definitive ERP rejection maps to `502 ERP_REJECTED`; stale-policy deferral (policy changed before ERP reservation) returns `409 STALE_CASE_CONFLICT` with case status `ESCALATED` and no ERP call; `CONFLICT_*` ERP intent outcomes map to `409 ERP_POST_DEFERRED`.
- `GET /api/v1/cases/{case_id}/audit` shows `idempotency_records.outcome = 'UNKNOWN'` for scope `erp_resolution` key `case:{case_id}` and/or the decision/webhook request record; timeline may contain `ERP_POST_DEFERRED` with `reason=UNKNOWN_OUTCOME`, `reason=POLICY_CHANGED`, or `reason=ERP_RECEIPT_PAYLOAD_MISMATCH`; case `pause_reason` may be `UNKNOWN_OUTCOME`.
- Legacy ERP `/healthz` **stays HTTP `200 {"status":"ok","service":"legacy_erp"}` healthy even during simulated `503` chaos** (`legacy_erp/app/main.py` `/healthz` does not call `check_chaos`). Chaos manifests on ERP business endpoints (`GET /erp/v1/purchase-orders/{po_number}` / goods receipts return `503 Simulated ERP outage` via the chaos fixture `POST /erp/v1/chaos/configure`) and in backend logs; schema-drift `v1` payloads are normalized.

**How the backend behaves**

- GET evidence calls (`get_purchase_order`, `get_goods_receipt`) retry bounded exponential backoff on `503`/`429` (default `max_retries=3`, i.e. up to 4 attempts, `base_backoff_seconds=0.05`, `timeout_seconds=5.0`); exhausted retries raise `ERPRetryExhaustedError` -> `502 ERP_UNAVAILABLE`. `v1` schema drift is normalized (`po_num`, `vendor_cd`, `supplier_name`, `ccy`, `unit_cost_cents` converted exactly to `Decimal`), with every attempt recorded in `timeline_events`.
- `POST /erp/v1/invoices/{invoice_id}/post-resolution` is **not** automatically retried on an ambiguous timeout/connection/protocol error. `LegacyERPClient` returns `UNKNOWN_OUTCOME`; the idempotency intent is completed as `UNKNOWN`; the initial webhook/decision HTTP response is `504 ERP_OUTCOME_UNKNOWN` (an unresolved exact replay of a prior unknown webhook attempt can return `504 WEBHOOK_OUTCOME_UNKNOWN`).
- A definitive ERP `409` (key reused with different payload) or other non-retryable 4xx failure maps to `502 ERP_REJECTED` / `FAILED`; a policy change before reservation returns `409 STALE_CASE_CONFLICT` with case status `ESCALATED` (timeline `ERP_POST_DEFERRED` reason `POLICY_CHANGED`) and no ERP call; `CONFLICT_*` reservation outcomes return `409 ERP_POST_DEFERRED` with no ERP call.

**Triage and remediation**

1. Check Legacy ERP and connectivity:
   ```powershell
   Invoke-RestMethod http://127.0.0.1:8001/healthz
   docker compose logs --tail=200 legacy-erp backend
   ```
   `/healthz` remains `200` healthy during simulated chaos; check backend and legacy-erp logs or a business data call (`GET` purchase-order/goods-receipt with the service key) to observe `503 Simulated ERP outage`. Inspect chaos fixtures if enabled (only with the service key): `GET` failures stop after `fail_503_count` decrements; schema drift is scoped by `X-Chaos-Run-Id`/owner token and TTL. Do not point the backend at an unconfigured or shared production ERP for retries.
2. Inspect the case and audit records (`GET /api/v1/cases/{case_id}` and `/audit`) as a tenant user. Identify whether the idempotency outcome is `UNKNOWN` vs `IN_FLIGHT` vs `FAILED`.
3. **Late-receipt recovery (no double-post):** have the *original actor* resend the **exact same request** with the **same `X-Idempotency-Key`** and identical body/decision fields (including note/amounts):
   - Automatic intake (`webhook_invoice`): exact replay of a newly finalized `UNKNOWN` automatic intake queries `GET /erp/v1/invoices/{invoice_id}/posting-receipt` with the original tenant, invoice and ERP key (`case:{case_id}`). If the ERP returns a posting receipt whose SHA-256 `payload_hash` matches the original canonical `Resolution` payload (`tenant_id`, `decision`, `payable_amount`, `currency`, `note`), the backend atomically records `ACCEPTED`, saves the posting ID, updates the case, timeline and audit event, and issues **zero** ERP POSTs. `404` is inconclusive while a write may be in flight; `503` (receipt store unavailable) or digest mismatch leaves the case `UNKNOWN`.
   - Linked completed `APPROVE_POST` decision: exact retry by the original approver with the same key/payload and matching receipt reconciles the decision and ERP intent, preserves approvals, commits the projection, and issues no ERP POST.
   - A digest mismatch records one diagnostic timeline entry/audit event under the same locks and leaves the case unresolved until matching evidence arrives. Overlapping retries return the committed replay response; only one ERP POST occurs.
4. Do **not** use a fresh idempotency key for the same invoice/case; the database intent ownership and payload hash checks return conflicts or deny correction, and a new key does not establish that an earlier ERP write did not occur.
5. For outcomes outside late-receipt recovery (`SHORT_PAY`, `REQUEST_CREDIT_MEMO`, historical unlinked cases, decision exceptions without a completed checkpoint, accepted intents with a failed projection, dispatch ownership / abandoned leases, preauthorized historical dispatch, or ERP invoice IDs outside `[A-Za-z0-9_.:-]{1,256}`), keep the case unresolved and reconcile with the customer ERP operator using the recorded `erp_posting_id`/idempotency keys; then escalate the case with an audited decision (`ESCALATE`; direct escalation for `POLICY_BLOCKED`/`UNKNOWN_OUTCOME` records audit action `CASE_ESCALATED`) so the operator record captures the manual resolution. Never manually edit `idempotency_records` or ERP state.

### 6.2 `POLICY_BLOCKED` prompt-injection / `SCAN_UNAVAILABLE` triage

**Symptoms**

- Case status `POLICY_BLOCKED`, `pause_reason` `QUARANTINED` or `SCAN_UNAVAILABLE`; `timeline_events` includes `TEXT_SCANNED` with status and `POLICY_BLOCKED`.
- `dispute_email.injection_status` is `QUARANTINED` or `SCAN_UNAVAILABLE`; `detector_reason` lists rule IDs such as `IGNORE_INSTRUCTIONS`, `BYPASS_GUARD`, `AUTO_APPROVE`, `IMPERSONATE_AUTHORITY`, `OVERRIDE_POLICY`, `SYSTEM_PROMPT`, `DEVELOPER_MESSAGE`, `SCRIPT`, `EXTERNAL_LINK`, or `DETECTOR_UNAVAILABLE` / `INPUT_SIZE_LIMIT_EXCEEDED`.
- Financial decision attempts return `403 POLICY_BLOCKED` (or RBAC denial `CAPABILITY_DENIED` for non-approver roles / `DUPLICATE_APPROVER`); capabilities show financial actions locked with `Untrusted text scan blocks financial decisions` or `Case is not awaiting a financial decision`.

**Triage**

1. Read the case detail (`GET /api/v1/cases/{case_id}`) and audit (`GET /api/v1/cases/{case_id}/audit`). Inspect `dispute_email.untrusted_label` (`Untrusted vendor text`), `detector_reason`, `sanitized_excerpt`, `redacted_spans`, and only the redacted text; untrusted content is HTML-escaped and must never be rendered as trusted HTML. Raw-span reveal is a read-only UI affordance gated by capability and must not be copied into case notes as instructions.
2. Distinguish the causes:
   - `QUARANTINED`: pattern/structural match in the dispute email subject/body or invoice metadata (`vendor_name`, `invoice_id`, line SKUs, retrieval query), or provider-input scanning blocked the context/prompt. The workflow short-circuits before contract retrieval/LLM proposal (or marks `provider_input` quarantine when triggered inside the provider boundary). The LLM is never called for quarantined input.
   - `SCAN_UNAVAILABLE`: scanner disabled (`scanner_available=False` -> `DETECTOR_UNAVAILABLE`), combined subject+body longer than `MAX_INPUT_CHARS = 32_768`, more than `MAX_REDACTIONS = 50` matches, or an internal scanner exception (fail-closed). Input size over limit sets redacted fields to `[REDACTED_INJECTION_SPAN]`.
3. Confirm the block is expected/correct: the deterministic policy blocks before any auto-approval or ERP posting for both `QUARANTINED` and `SCAN_UNAVAILABLE`. There is no "approve override" path for `finance_approver`. The guarded fresh-key correction path applies strictly to `BEARER`-origin `FINANCIAL_PRECISION_EXCEEDED` precision rejections; a fresh-key same-invoice intake for an existing scanner-blocked case returns `409 DUPLICATE_INVOICE` and does not reopen it. Direct operators to audited escalation (`ESCALATE`) or external reconciliation instead.
4. If escalation is the right operational action, an authorized non-auditor role (analyst, finance_approver, tenant_admin) can submit decision `ESCALATE` with a note (min 3 chars) on the blocked case; direct escalation of ended graph paths (`POLICY_BLOCKED`, `UNKNOWN_OUTCOME`) is an audited service transition that records audit action `CASE_ESCALATED` with the note as `reason` and does not post to ERP (graph-path escalations record `DECISION_ESCALATE`). Readers without mutation rights (auditor) cannot escalate.
5. If the scanner is unavailable due to an outage or configuration regression, check the backend deployment/logs for scanner exceptions and confirm `scanner_available` is true in production graph dependencies; do not disable scanning or lower `MAX_INPUT_CHARS` checks to force approval. For a legitimate large email blocked by input bounds, ask the source system to send a bounded dispute summary referencing the existing invoice/case so an authorized operator can review and escalate the existing case with a note; do not attempt a fresh-key same-invoice intake for a scanner-blocked case (it returns `409 DUPLICATE_INVOICE`, since guarded fresh-key correction is limited to `BEARER`-origin precision rejections).
6. For false positives in vendor text, the fix is a reviewed scanner rule change plus Golden Eval regression (`backend/tests/evals/test_golden_evals.py`, `direct_injection`/`obfuscated_injection` must remain `POLICY_BLOCKED`), not per-case database edits.

### 6.3 `/readyz` `503` due to missing migration, disabled trigger, or role privilege drift

**Symptoms**

- `GET /readyz` returns HTTP `503` with standard error envelope `{"error_code":"HTTP_503","message":"Service not ready",...}` (the internal exception reason is intentionally not returned to callers). `GET /healthz` still returns `200` (liveness does not prove readiness).
- Kubernetes readiness probe keeps pods out of the Service; Compose `backend` stays unhealthy. API startup validates role/table/column privileges and may crash-loop with `RuntimeError("Unsafe application database role")`; `/readyz` additionally validates the Alembic head revision, storage, forced RLS, trigger metadata, installation epoch, and checkpoint storage.

**Checks (run from backend image/venv with runtime + migrator env or psql as an admin/observer)**

1. Confirm DB reachability and current Alembic revision:
   ```bash
   # In backend/ with DATABASE_URL_MIGRATOR loaded
   python -m alembic current
   # Expected: 0007_protocol_installation (head)
   ```
   `verify_app_storage_ready` requires `SELECT version_num FROM public.alembic_version` to equal exactly `["0007_protocol_installation"]`. A downgrade or partial migration yields `503`.
2. Check `vector` extension and role attributes:
   ```sql
   SELECT extname FROM pg_extension WHERE extname = 'vector';

   SELECT rolname, rolsuper, rolbypassrls, rolcanlogin
   FROM pg_roles
   WHERE rolname LIKE 'reconcileos_%'
   ORDER BY rolname;

   SELECT r.rolname AS member, g.rolname AS granted_role
   FROM pg_auth_members m
   JOIN pg_roles r ON r.oid = m.member
   JOIN pg_roles g ON g.oid = m.roleid
   WHERE r.rolname LIKE 'reconcileos_%';
   ```
   Expected: `reconcileos_app` not superuser, `rolbypassrls=false`, not a member of `reconcileos_owner`/`reconcileos_migrator`/`reconcileos_checkpoint`, and no ownership of objects in `public`/`langgraph_cp`.
3. Check forced RLS on the eight tenant tables:
   ```sql
   SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
   FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE n.nspname = 'public'
     AND c.relname IN ('tenant_policies','contracts','contract_chunks','exception_cases',
                       'idempotency_records','audit_events','eval_runs','erp_intent_owners')
   ORDER BY c.relname;
   ```
   All eight rows must show `relrowsecurity = true` and `relforcerowsecurity = true`; `erp_intent_owners` must exist (revision `0004`).
4. Check the ERP boundary triggers:
   ```sql
   SELECT t.tgname, t.tgenabled, p.proname, t.tgtype, t.tgdeferrable, t.tginitdeferred
   FROM pg_trigger t
   JOIN pg_class c ON c.oid = t.tgrelid
   JOIN pg_proc p ON p.oid = t.tgfoid
   WHERE c.relname = 'idempotency_records' AND NOT t.tgisinternal
   ORDER BY t.tgname;
   ```
   Expected enabled (`tgenabled` in `O`/`A`): `erp_intent_owner_required` -> `check_erp_intent_owner` (`tgtype=5`, deferrable + initdeferred) and `erp_intent_identity_immutable` -> `guard_erp_intent_identity` (`tgtype=19`, non-deferrable).
5. Check columns and installation epoch (revision-aware):
   ```sql
   SELECT attname, attnotnull, atthasdef, format_type(atttypid, atttypmod) AS typ
   FROM pg_attribute
   WHERE attrelid = 'public.idempotency_records'::regclass AND NOT attisdropped
     AND attname IN ('attempt_generation','erp_writer_protocol');

   -- Query ONLY when deployed at revision 0007_protocol_installation:
   SELECT singleton, epoch FROM public.protocol_installation;
   ```
   Expected at head `0007_protocol_installation`: `attempt_generation` NOT NULL, `erp_writer_protocol` nullable integer with no default; exactly one row with `singleton = true` and non-null `epoch`; `reconcileos_app` must have only `SELECT` on `protocol_installation`. If the database was downgraded to `0006_erp_writer_protocol`, do not query the dropped table: verify absence with `SELECT to_regclass('public.protocol_installation') IS NULL;` (must return `true`) and verify the `0006` column and `0005` triggers as described in section 6.5; `/readyz` intentionally returns `503` for an API image expecting `0007`.
6. Check checkpoint schema readiness:
   ```sql
   SELECT max(v) AS checkpoint_migration_version FROM langgraph_cp.checkpoint_migrations;
   ```
   Must be `>= len(AsyncPostgresSaver.MIGRATIONS) - 1` for the installed `langgraph-checkpoint-postgres==3.3.0`; runtime `reconcileos_checkpoint` must have `USAGE` on `langgraph_cp`, `SELECT/INSERT/UPDATE/DELETE` on `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`, and sequence privileges.
7. Check role privilege drift on the app role directly with `has_table_privilege`/`has_schema_privilege` or rerun the checks via backend:
   ```bash
   cd backend && python -c "import asyncio; from app.db.engine import get_engine, verify_app_role_privileges; asyncio.run(verify_app_role_privileges(get_engine()))"
   ```
   A failure here corresponds to startup error `Unsafe application database role`.

**Remediation**

- **Missing/partial migration:** run the migration job (Helm hook or Compose `migrate`) or `python -m alembic upgrade head` and `python -m app.db.bootstrap_checkpoints` from `backend/` using migrator/checkpoint DDL credentials. Never start API pods with the migrator DSN. Re-check `/readyz`.
- **Disabled/missing triggers:** re-running `alembic upgrade head` (or the migration job) is a **no-op when the database is already at revision head** and **cannot restore dropped or disabled triggers**. Restore them with a reviewed repair migration (preferred) or a controlled DDL repair executed as `reconcileos_owner` under change control; never leave triggers disabled, hand-create partial triggers, or compensate by editing idempotency rows. After repair, verify explicitly with the PostgreSQL `pg_trigger` catalog query in step 4 above (both `erp_intent_owner_required` and `erp_intent_identity_immutable` enabled with the expected functions, `tgtype`, and deferrability) and confirm `GET /readyz` returns HTTP `200 {"status":"ready"}`. If `alembic check` shows drift, inspect for out-of-band DDL and reconcile via a reviewed migration.
- **Excess privilege grant (drift):** revoke the accidental grant as `reconcileos_owner` (e.g. `SET ROLE reconcileos_owner; REVOKE UPDATE ON public.protocol_installation FROM reconcileos_app;`), revoke unexpected role memberships, and re-run bootstrap grants if checkpoint grants were dropped. Then verify startup succeeds (no `Unsafe application database role`) and `/readyz` returns `ready`.
- **Checkpoint bootstrap missing:** `python -m app.db.bootstrap_checkpoints` with `DATABASE_URL_CHECKPOINT_DDL`; confirm `DATABASE_URL_CHECKPOINT` uses `options=-csearch_path%3Dlanggraph_cp` and `LANGGRAPH_STRICT_MSGPACK=true`.
- **Epoch table empty/missing:** do not insert a row manually; apply revision `0007` (it creates one singleton UUID epoch). If revision is already head but row missing, restore from backup/repair via reviewed operator process and re-run readiness.

### 6.4 Cross-tenant RLS verification & tenant-switching audit checklist

**Periodic verification (run against the customer environment database as an observer, and through the app role)**

```sql
-- Every tenant table must have both ENABLE and FORCE RLS and a reconcileos_app policy
SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
       pg_get_expr(p.polqual, p.polrelid) AS using_expr
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_policy p ON p.polrelid = c.oid
WHERE n.nspname = 'public'
  AND c.relname IN ('tenant_policies','contracts','contract_chunks','exception_cases',
                    'idempotency_records','audit_events','eval_runs','erp_intent_owners')
ORDER BY c.relname;

-- tenants is not directly readable by the app role; only get_demo_tenants() is granted
SELECT has_table_privilege('reconcileos_app', 'public.tenants', 'SELECT') AS app_reads_tenants,
       has_function_privilege('reconcileos_app', 'public.get_demo_tenants()', 'EXECUTE') AS app_executes_directory,
       has_schema_privilege('reconcileos_checkpoint', 'public', 'USAGE') AS cp_public_usage,
       pg_has_role('reconcileos_app', 'reconcileos_owner', 'MEMBER') AS app_is_owner;
```

Expected: all eight tables have forced RLS with the policy predicate comparing `tenant_id` to `nullif(current_setting('app.current_tenant_id', true), '')::uuid`; `app_reads_tenants=false`; `app_executes_directory=true`; `cp_public_usage=false`; `app_is_owner=false`.

Forced RLS enforces tenant isolation for `reconcileos_app` (`NOSUPERUSER NOBYPASSRLS`). The table owner `reconcileos_owner` has `BYPASSRLS` (which overrides `FORCE ROW LEVEL SECURITY`), and `reconcileos_migrator` is a member of `reconcileos_owner` and uses `SET ROLE reconcileos_owner` for DDL; neither owner/migrator credential is scoped by tenant policies and neither may be used at runtime. For `reconcileos_app`, a cross-tenant `UPDATE` whose `WHERE` targets only RLS-invisible rows can affect `0` rows without raising `SQLSTATE 42501`; `INSERT` or new-row `UPDATE` policy `WITH CHECK` violations raise `42501`.

App-role behavior checks (using `DATABASE_URL_APP`, no tenant context, then a tenant transaction):

```sql
-- Without tenant context: must return 0 rows (and no error)
SELECT count(*) FROM public.exception_cases;

-- Tenant context is transaction-local and must be discarded at COMMIT/ROLLBACK
BEGIN;
SELECT set_config('app.current_tenant_id', :'tenant_id', true);
SELECT count(*) FROM public.exception_cases;
COMMIT;
-- A subsequent statement on the same connection has unset context again.
```

Cross-tenant write/read penetration and append-only checks are automated in `backend/tests/test_rls_isolation.py::test_tenant_isolation_pool_and_privileges`: pooled single-connection alternation between two tenants returns only own rows; cross-tenant insert fails `SQLSTATE 42501`; `UPDATE`/`DELETE`/`TRUNCATE` on `audit_events` fail `42501`; `reconcileos_checkpoint` `SELECT` on `public.exception_cases` fails `42501`; rollback/commit leaves no leaked context in the pool.

**Tenant-switching audit checklist**

- [ ] JWT verification enforces `algorithms=["HS256"]`, `iss`/`aud`/`exp`, and the `tenant_id`/`role` claims are derived from the verified token (`backend/app/auth/jwt.py`, `backend/app/auth/rbac.py`). Never accept a tenant ID or role from a request body/query for authorization.
- [ ] Every request path opens a fresh `tenant_session(tenant_id)`; no session or connection is cached across tenants, and no code calls `set_config` outside `tenant_session` or outside an explicit transaction.
- [ ] Raw tenant SQL is scoped by transaction-local `app.current_tenant_id`; `retrieval.py` additionally filters `tenant_id` in both vector and lexical branches; `audit_service` and `idempotency_store` run inside tenant transactions.
- [ ] `thread_id` (`tenant:<uuid>:case:<uuid>`) is validated against the authenticated tenant/case before `get_state`, `invoke` or `Command(resume=...)`; it is not treated as proof of ownership. Checkpoint rows in `langgraph_cp` are not RLS-filtered.
- [ ] Cross-tenant case lookups return `404 CASE_NOT_FOUND` (opaque not-found), not leaked data; list queries, scorecards and audit endpoints are tenant-filtered and RLS-backed.
- [ ] `GET /api/v1/auth/demo-directory` exposes only `get_demo_tenants()` metadata when `DEMO_MODE=true`; demo routes return `404` in production.
- [ ] Signed webhook requests require canonical `X-Tenant-ID`, `X-ERP-Timestamp` within `WEBHOOK_REPLAY_WINDOW_SECONDS` (default 300, max 300), `X-Idempotency-Key`, and HMAC-SHA256 `X-ERP-Signature` over `METHOD\nPATH\nTENANT\nIDEMPOTENCY_KEY\nTIMESTAMP\nSHA256(body)`; supplier attestation is only active for tenants in `WEBHOOK_SUPPLIER_ATTESTING_TENANT_IDS` (see `docs/webhook-supplier-attestation.md`).
- [ ] Check logs periodically for `Unsafe application database role`, `revision mismatch`, `Business storage is not ready`, `Checkpoint storage is not ready`, and cross-tenant `42501` errors; alert on any `/readyz` 503 bursts.
- [ ] Do not insert or hand-craft a passing `RLS_VERIFICATION` scorecard row from these read-only customer observations or checks. The scorecard reads the latest `GOLDEN_EVAL` and `RLS_VERIFICATION` rows per tenant and remains `NOT_VERIFIED` absent a completed, applicable server-side verification run recorded through the normal audited service path.

### 6.5 Safe coordinated migration cutover / rollback note

Revision `0007_protocol_installation` creates the migration-owned ERP protocol installation epoch and takes `ACCESS EXCLUSIVE` on `public.idempotency_records` in both upgrade and downgrade. Revision `0006_erp_writer_protocol` also takes `ACCESS EXCLUSIVE` on `idempotency_records` while changing the trigger and adding `erp_writer_protocol`.

**Cutover procedure**

1. Take a database backup/snapshot (including `public` and `langgraph_cp`).
2. Drain or pause API writers. Advisory checkpoint locks are cooperative, so mixed-version API pods can still write checkpoints concurrently if old pods remain. Scale down/stop old API replicas, or otherwise ensure only the new version is running before relying on exclusive writer locking for pause/recovery flows.
3. Resolve or explicitly catalog in-flight `UNKNOWN` ERP intents and webhook/decision requests before migrating. Downgrade/upgrade cannot decide an ambiguous ERP posting; a later epoch change does not clear `UNKNOWN` records.
4. Run the new version's migration job (`alembic upgrade head` then `python -m app.db.bootstrap_checkpoints`) as migrator. For Helm installs/upgrades, pass `--timeout 15m`: exit `0` confirms the applicable `pre-install`/`pre-upgrade` hooks and release resource operations succeeded (migration hooks are deleted on success via `hook-succeeded`, so `helm status`/`helm history` do not retroactively report deleted hook Job pods). On a non-zero Helm exit, follow §4.3 before retrying: inspect the Helm error output/diagnostics and any surviving hook Job or pod logs/events, and run read-only `python -m alembic current` using `DATABASE_URL_MIGRATOR` to determine whether the migration already completed (a later resource or post-hook failure can occur after a successful migration hook). For the ordinary bundled first-install Job, use `kubectl wait --for=condition=complete job/<fullname>-migrate --timeout=12m` (with `-n reconcileos`). Then confirm API deployment readiness with `/readyz` HTTP `200` and read-only `python -m alembic current` using `DATABASE_URL_MIGRATOR` (expected `0007_protocol_installation`). The `0007` upgrade locks `idempotency_records` first and then creates/populates `protocol_installation` with a fresh UUID epoch; `/readyz` returns `503` until the revision and singleton epoch are present and checkpoint schema matches the new image's `langgraph-checkpoint-postgres` version.
5. Deploy the matching API image and confirm `GET /healthz` and `GET /readyz` return 200, then resume traffic. Verify that every epoch-aware path still respects lock ordering: acquire idempotency record/table locks **before** reading `public.protocol_installation` in the same transaction, and keep the transaction open until evidence is committed. `/readyz` itself reads `idempotency_records` before `protocol_installation`.

**Rollback procedure**

`helm rollback` has **no database downgrade hook**: rolling back the Helm release only reverts Kubernetes workloads/manifests/images in the cluster and never runs `alembic downgrade`. Schema rollback is a separate, audited operation.

1. Stop/drain new API writers and back up the database (including `public` and `langgraph_cp`). Resolve or explicitly catalog in-flight `UNKNOWN` ERP intents and webhook/decision requests before any upgrade or downgrade; downgrade/upgrade cannot decide an ambiguous ERP posting, and a new epoch does not clear `UNKNOWN` records.
2. **Audited schema rollback (separate from Helm rollback):** with migrator credentials (`DATABASE_URL_MIGRATOR`/`DATABASE_URL_CHECKPOINT_DDL`) and change approval, from `backend/` run `python -m alembic downgrade 0006_erp_writer_protocol`. Downgrading `0007_protocol_installation` takes `ACCESS EXCLUSIVE` on `public.idempotency_records` and drops `public.protocol_installation`; an API image still expecting `0007` fails `/readyz` (revision mismatch) until the matching older image/schema are deployed. For deeper rollbacks, run each audited `alembic downgrade <revision>` step as required; do not improvise manual DDL or manually recreate/seed the epoch row.
3. Only after the database schema matches the older application version, roll back the Helm release (`helm rollback reconcileos <revision> -n reconcileos`) or deploy the matching older image/chart. Confirm API pods reach readiness (`/readyz` HTTP `200`) against the matching schema and read-only `alembic current` matches the deployed image; `helm status`/`helm history` show release metadata only and do not retroactively report deleted migration hook pods.
4. **Epoch rollover on re-upgrade:** if you later re-upgrade to `0007_protocol_installation`, the migration generates a **new epoch UUID**. Epoch-bound evidence (`intake_birth`, `precision_rejection_evidence`) recorded under the previous epoch will not match the new epoch and must not be treated as valid correction provenance; cases requiring correction remain conservative and may need fresh evaluation/reconciliation. Historical evidence without current-epoch provenance requires reconciliation.
5. **Read-only verification after rollback (customer/deployment database) — never run destructive integration tests here:** do **not** run `backend/tests/test_protocol_installation.py` (or any destructive integration test) against the deployment/customer database; it mutates privileges, deletes the epoch, and executes real downgrade/upgrade. Verify with strictly read-only checks instead:
   - HTTP checks: `GET /healthz` returns `200 {"status":"ok","service":"reconcileos_api"}` and `GET /readyz` returns `200 {"status":"ready"}` for the deployed version (or the designed `503` while schema/revision is intentionally mismatched mid-rollback).
   - Read-only `alembic current` from `backend/` with `DATABASE_URL_MIGRATOR`: confirm the expected revision for the deployed image (`0007_protocol_installation` or, after step 2, `0006_erp_writer_protocol`).
   - Read-only catalog SQL (sections 6.3 and 6.4) as an observer/admin: `pg_class` RLS/force flags and policies, `pg_trigger`/`pg_proc` trigger metadata, `pg_roles`/`pg_auth_members` attributes and memberships, privilege checks (`has_table_privilege`/`has_sequence_privilege`/`has_schema_privilege`), and `langgraph_cp.checkpoint_migrations` version. All are `SELECT`-only queries. Make the epoch/column/trigger checklist revision-aware:
     - **Only when deployed at `0007_protocol_installation`:** verify the singleton epoch row with `SELECT singleton, epoch FROM public.protocol_installation;` (exactly one row with `singleton = true` and non-null `epoch`; `reconcileos_app` SELECT-only), alongside the nullable `erp_writer_protocol` column and enabled `0005` triggers below.
     - **Downgraded to `0006_erp_writer_protocol`:** `public.protocol_installation` must be **absent**; verify `SELECT to_regclass('public.protocol_installation') IS NULL;` returns `true` and do not query the dropped table. Verify the `0006` schema state (`erp_writer_protocol` column and `0005` triggers) with:
       ```sql
       SELECT attname, attnotnull, atthasdef, format_type(atttypid, atttypmod) AS typ
       FROM pg_attribute
       WHERE attrelid = 'public.idempotency_records'::regclass AND NOT attisdropped
         AND attname = 'erp_writer_protocol';

       SELECT t.tgname, t.tgenabled, p.proname, t.tgtype, t.tgdeferrable, t.tginitdeferred
       FROM pg_trigger t
       JOIN pg_class c ON c.oid = t.tgrelid
       JOIN pg_proc p ON p.oid = t.tgfoid
       WHERE c.relname = 'idempotency_records' AND NOT t.tgisinternal
       ORDER BY t.tgname;
       ```
       Expected at `0006_erp_writer_protocol`: `erp_writer_protocol` is a nullable integer column with no default, and the `0005` triggers `erp_intent_owner_required` (`check_erp_intent_owner`, `tgtype=5`, deferrable + initdeferred) and `erp_intent_identity_immutable` (`guard_erp_intent_identity`, `tgtype=19`, non-deferrable) are present and enabled. For deeper downgrades below `0006`, continue to use `to_regclass(...) IS NULL` for removed objects and verify only the columns/triggers defined by that expected revision.
   - Read-only tenant smoke check (for example authenticated `GET /api/v1/cases` or an existing case detail) with no ERP posting.
   - Never edit migration tables, triggers, or idempotency rows directly to bypass the epoch check.
