# Self-Host ReconcileOS

Start with the local Workbench and its six demo scenarios. Add Azure for hosted inference and embeddings, or deploy the API and Workbench on Kubernetes. For operational procedures, see the [Deployment Runbook](DEPLOYMENT_RUNBOOK.md).

## Prerequisites & Service Map

- **Docker Compose** — Git and Docker Engine with Compose v2 (`docker compose`). For development or tests outside containers, use Python `>=3.12,<3.14` and Node.js 22.12+ on the Node 22 line for the pinned Vite toolchain.
- **Kubernetes** — A cluster, Helm v3, `kubectl`, a maintained Ingress controller, and externally managed PostgreSQL 16 with the pgvector `vector` extension. The chart's default `networkPolicy.ingressNamespaceSelector` matches `ingress-nginx`; update it to match your cluster's actual ingress controller namespace.

| Compose service | Local address or job | Health and storage |
| :--- | :--- | :--- |
| `frontend` | `http://localhost:5173` → nginx `:8080` | `GET /healthz` |
| `backend` | `http://localhost:8000` → FastAPI `:8000` | `GET /healthz` and `GET /readyz` |
| `legacy-erp` | `http://127.0.0.1:8001` | `GET /healthz`, simulated ERP with SQLite state in `legacy_erp_data` |
| `postgres` | `postgres:5432` on the Docker network | `pgvector/pgvector:1.0.0-pg16` base image, `pg_isready`, persistent `postgres_data`, [four-role initialization](../postgres/init/01-roles-and-extensions.sh) |
| `migrate` | One-shot `alembic upgrade head && python -m app.db.bootstrap_checkpoints` | Runs after PostgreSQL is healthy |
| `seed` | One-shot `python -m app.services.seed_service` | Runs after migration and installs demo tenants, policies, contracts, and embeddings |

## Option 1: Local Self-Hosting with Docker Compose

The zero-cost local defaults are `LLM_PROVIDER=mock`, `DEMO_MODE=true`, `LANGGRAPH_STRICT_MSGPACK=true`, `LANGSMITH_TRACING=false`, and `LANGCHAIN_TRACING_V2=false`. The running application needs no cloud account, provider API key, or external network access. A first build may need internet access to fetch images and dependencies. The published ports bind to loopback, and the built-in credentials are for local development.

### Clone and configure

**Bash or another POSIX shell**

```sh
git clone https://github.com/Ryuki0x1/ReconcileOS.git
cd ReconcileOS
# Optional for custom local settings: cp .env.example .env
```

**PowerShell**

```powershell
git clone https://github.com/Ryuki0x1/ReconcileOS.git
Set-Location ReconcileOS
# Optional for custom local settings: Copy-Item .env.example .env
```

With no `.env`, Compose supplies working local defaults. If you copy [`.env.example`](../.env.example), replace every `CHANGE_ME_LOCAL_ONLY` placeholder before starting. Set distinct `POSTGRES_PASSWORD`, `MIGRATOR_DB_PASSWORD`, `APP_DB_PASSWORD`, and `CHECKPOINT_DB_PASSWORD`, plus a `JWT_SECRET_KEY` of at least 32 bytes and a non-empty ASCII `LEGACY_ERP_API_KEY`.

| Password | DSN entries to update in the same edit |
| :--- | :--- |
| `POSTGRES_PASSWORD` | None. The bootstrap administrator has no service DSN. |
| `MIGRATOR_DB_PASSWORD` | `DATABASE_URL_MIGRATOR` and `DATABASE_URL_CHECKPOINT_DDL` |
| `APP_DB_PASSWORD` | `DATABASE_URL_APP` |
| `CHECKPOINT_DB_PASSWORD` | `DATABASE_URL_CHECKPOINT` |

Use URL-safe characters in the database passwords or percent-encode the password component in each DSN. You can remove all `DATABASE_URL_*` lines from `.env` and let Compose construct the URLs from the password variables. That path requires URL-safe passwords. Leaving placeholder credentials in the DSNs breaks migration or startup.

PostgreSQL's init script runs only on an empty volume. After first boot, coordinate any password changes with explicit `ALTER ROLE ... PASSWORD ...` in PostgreSQL and update the corresponding Compose configuration, or reset disposable local data with `docker compose down -v` before starting again. The reset deletes both local data volumes.

### Start and verify

Run these commands from the repository root in either shell:

```sh
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

After the backend is healthy, check all four endpoints. In a POSIX shell:

```sh
curl -fsS http://localhost:8000/healthz
curl -fsS http://localhost:8000/readyz
curl -fsS http://127.0.0.1:8001/healthz
curl -fsS http://localhost:5173/healthz
```

In PowerShell:

```powershell
Invoke-RestMethod http://localhost:8000/healthz
Invoke-RestMethod http://localhost:8000/readyz
Invoke-RestMethod http://127.0.0.1:8001/healthz
Invoke-RestMethod http://localhost:5173/healthz
```

`/readyz` returns `{"status":"ready"}` after checking the app role's privileges, `vector`, Alembic head `0007_protocol_installation`, Forced RLS on all eight tenant tables, the ERP intent triggers, the singleton protocol installation epoch, and the `langgraph_cp` checkpoint schema. The API and ERP liveness responses identify `reconcileos_api` and `legacy_erp` respectively. The frontend returns `ok`.

Open **<http://localhost:5173>** and follow the [Workbench walkthrough](#step-by-step-usage-walkthrough).

### Develop, inspect logs, or tear down

For frontend hot reload, free port `5173` and keep the Compose API running. Vite serves `http://localhost:5173`, which FastAPI's `CORSMiddleware` allows.

```sh
docker compose stop frontend
npm --prefix frontend ci
npm --prefix frontend run dev
```

Use `docker compose logs -f backend migrate seed legacy-erp` to follow startup logs. Use `docker compose down` to stop the stack and retain its data. For a full reset that deletes local cases, policy edits, and the ERP ledger, run `docker compose down -v`.

## Option 2: Self-Hosting with Azure OpenAI / Azure AI Foundry

Set `LLM_PROVIDER=azure`. Use the Azure resource endpoint for `AZURE_OPENAI_ENDPOINT`, and set `AZURE_OPENAI_DEPLOYMENT` to the chat deployment name (default `gpt-4o-mini`). For embeddings, set `AZURE_OPENAI_EMBEDDING_DEPLOYMENT` to the deployment name (default `text-embedding-3-small`). The embedding deployment must support `dimensions=384` to match PostgreSQL `vector(384)`.

| `AZURE_OPENAI_MODE` | Endpoint and SDK behavior |
| :--- | :--- |
| `classic` (default) | `AzureChatOpenAI` uses `AZURE_OPENAI_ENDPOINT` and explicit `AZURE_OPENAI_API_VERSION`, which defaults to `2024-10-21`. |
| `foundry_v1` | `AsyncOpenAI` normalizes the base URL to `<endpoint>/openai/v1/` and uses `beta.chat.completions.parse`. Requests omit the `api-version` query parameter. Settings still require a non-blank `AZURE_OPENAI_API_VERSION`. |

| Authentication | Settings |
| :--- | :--- |
| API key | Set `AZURE_USE_WORKLOAD_IDENTITY=false` and supply `AZURE_OPENAI_API_KEY`. |
| Microsoft Entra ID Workload Identity | Set `AZURE_USE_WORKLOAD_IDENTITY=true` and leave `AZURE_OPENAI_API_KEY` empty. `DefaultAzureCredential` requests scope `https://cognitiveservices.azure.com/.default`. The `seed` and `backend` containers both need access to the configured identity. |

### Configure and reseed local Compose

Create a local `docker-compose.azure.yml` beside `docker-compose.yml`. Keep real credentials in your uncommitted `.env` or environment. This override gives `seed` and `backend` the same provider, deployment, and authentication settings. [Deployment Runbook §3.2](DEPLOYMENT_RUNBOOK.md#32-mode-selection)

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

Set `LLM_PROVIDER=azure` explicitly in `.env`, replacing the example's `mock` setting. Configure the endpoint, deployment names, and chosen authentication. If switching an existing local stack, stop `frontend` and `backend` before reseeding so no API worker queries the store during the switch. The seed job updates existing demo contract vectors in place. Mock and Azure embeddings use incompatible spaces, so reseed before switching in either direction.

```sh
docker compose -f docker-compose.yml -f docker-compose.azure.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.azure.yml stop frontend backend
docker compose -f docker-compose.yml -f docker-compose.azure.yml build postgres migrate seed
docker compose -f docker-compose.yml -f docker-compose.azure.yml run --rm seed
docker compose -f docker-compose.yml -f docker-compose.azure.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.azure.yml exec -T backend python -c "from app.config import get_settings; s=get_settings(); print(s.llm_provider, s.azure_openai_mode, s.azure_openai_endpoint, bool(s.azure_use_workload_identity))"
```

The config probe should print `azure`, the selected mode, the endpoint, and the Workload Identity flag. Check readiness with `curl -fsS http://localhost:8000/readyz` or `Invoke-RestMethod http://localhost:8000/readyz`. Use a `CLEAN` simulator case such as **Contract-tier price variance** in local demo mode to exercise retrieval and the provider path. `/readyz` checks local service dependencies.

**Optional LangSmith tracing.** Set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY`, and optionally `LANGSMITH_PROJECT` (default `reconcileos-fde`). Keep `LANGCHAIN_TRACING_V2=false`. The [tracing adapter](../backend/app/integrations/tracing.py) forces global SDK tracing off and enables explicit masked graph contexts with `hide_inputs=True`, `hide_outputs=True`, `hide_metadata=True`, and a redaction anonymizer. Local `timeline_events` work without LangSmith.

Only cases whose scan returns `CLEAN` reach Azure. The LLM proposes a resolution and deterministic `Decimal` policy decides whether the case can proceed. [Policy ADR](adr/002-deterministic-policy-vs-llm.md)

## Option 3: Self-Hosting on Kubernetes via Helm

Use the [Helm chart](../deploy/helm/reconcileos/) with images that match your repository revision. Push the API (`backend/`), ERP (`legacy_erp/`), and frontend (`frontend/`) images to a registry your cluster can pull from. Set `images.api`, `images.erp`, and `images.frontend` in your values file. The [frontend Dockerfile](../frontend/Dockerfile) bakes the API origin into the SPA at build time. Build it for the final HTTPS host, for example:

```sh
docker build --build-arg VITE_API_BASE_URL=https://reconcileos.example.com -t registry.example.com/reconcileos/frontend:0.1.0 ./frontend
```

### Prepare the namespace and Secrets

Create the namespace with `kubectl create namespace reconcileos` if it does not already exist. Before installing the chart, create both Secrets in that namespace from your secret manager. Keep actual credentials out of Helm values and source control. [Secret creation examples](DEPLOYMENT_RUNBOOK.md#42-preparing-secrets)

| Secret and chart value | Keys |
| :--- | :--- |
| `reconcileos-runtime-secrets` (`secrets.runtimeExistingSecret`) | `DATABASE_URL_APP`, `DATABASE_URL_CHECKPOINT`, `JWT_SECRET_KEY` (non-placeholder, at least 32 bytes), `LEGACY_ERP_API_KEY` (non-placeholder, non-empty ASCII) |
| Optional runtime keys | `AZURE_OPENAI_API_KEY` for Azure API key auth. Omit it with Workload Identity. `LANGSMITH_API_KEY` is required when `langsmith.tracing=true`. With `webhooks.enabled=true`, configure `WEBHOOK_TENANT_SECRETS` and, for connectors that attest supplier identity, `WEBHOOK_SUPPLIER_ATTESTING_TENANT_IDS`. [Webhook supplier attestation](webhook-supplier-attestation.md) |
| `reconcileos-migrator-secrets` (`secrets.migratorExistingSecret`) | `DATABASE_URL_MIGRATOR`, `DATABASE_URL_CHECKPOINT_DDL`. Add `POSTGRES_PASSWORD`, `MIGRATOR_DB_PASSWORD`, `APP_DB_PASSWORD`, and `CHECKPOINT_DB_PASSWORD` only when `bundledPostgres.enabled=true`. |

Chart validation requires distinct Secret names, distinct API and migrator ServiceAccount names (default `<fullname>-api` and `<fullname>-migrator`), and disjoint runtime and migrator Secret key names. API pods get the app and checkpoint runtime URLs. The migration job gets only the migrator and checkpoint DDL URLs.

Use `postgresql+psycopg://` URLs for `DATABASE_URL_APP` (`reconcileos_app`) and `DATABASE_URL_MIGRATOR` (`reconcileos_migrator`). Use `postgresql://` URLs with `options=-csearch_path%3Dlanggraph_cp` for `DATABASE_URL_CHECKPOINT` (`reconcileos_checkpoint`) and `DATABASE_URL_CHECKPOINT_DDL` (`reconcileos_migrator`). Point all four at the same database. Configure transport verification and trust for your PostgreSQL provider in the client connection settings.

### Database Mode A: External PostgreSQL for production

Pre-provision PostgreSQL 16, enable `vector`, and create `reconcileos_owner`, `reconcileos_migrator`, `reconcileos_app`, and `reconcileos_checkpoint`. Work with the database administrator to reproduce the schema ownership and privilege boundary from the [PostgreSQL initialization script](../postgres/init/01-roles-and-extensions.sh) using the managed service's administrative account. Ensure both migration and API pods can connect to PostgreSQL.

Save an operator-owned `values.prod.yaml`. Substitute your published image repositories and tags, Ingress controller namespace, and actual PostgreSQL destination CIDRs. The chart accepts IPv4 prefixes `/1` through `/32`. Use the narrowest ranges that cover the database endpoint.

```yaml
appEnv: prod
demoMode: false
langgraph:
  strictMsgpack: true
externalDatabase:
  enabled: true
  port: 5432
bundledPostgres:
  enabled: false
erp:
  persistence:
    enabled: true
images:
  api:
    repository: registry.example.com/reconcileos/api
    tag: "0.1.0"
  erp:
    repository: registry.example.com/reconcileos/legacy-erp
    tag: "0.1.0"
  frontend:
    repository: registry.example.com/reconcileos/frontend
    tag: "0.1.0"
networkPolicy:
  enabled: true
  ingressNamespaceSelector:
    matchLabels:
      kubernetes.io/metadata.name: ingress-system
  externalDatabaseCidrs:
    - 10.42.0.10/32
```

For Azure, merge `llm.provider: azure`, `azure.mode`, `azure.endpoint`, `azure.apiVersion`, `azure.deployment`, and `azure.embeddingDeployment` into your values. For AKS Workload Identity, enable the cluster OIDC issuer and Workload Identity, then federate a managed identity with access to the Azure resource to the API ServiceAccount (`system:serviceaccount:reconcileos:reconcileos-api` with these names). Set `azure.workloadIdentity.enabled: true` and `azure.workloadIdentity.clientId` to its client ID. The chart configures the API ServiceAccount annotation and pod label. [Deployment Runbook §3.2](DEPLOYMENT_RUNBOOK.md#32-mode-selection)

Set `networkPolicy.azureEgressCidrs` to cover Azure OpenAI or Foundry HTTPS, Entra token exchange (`login.microsoftonline.com` or your identity proxy), and LangSmith HTTPS if enabled. Use your cluster's controlled egress path for hostname-based rules. Configure the chart's DNS selectors to match your cluster DNS and use a CNI that enforces NetworkPolicy. [NetworkPolicy requirements](DEPLOYMENT_RUNBOOK.md#44-networkpolicy-defaults-and-operator-requirements)

For first install, validate and deploy as follows. For an existing release, apply the runbook's coordinated migration procedure before upgrading.

```sh
helm lint deploy/helm/reconcileos -f values.prod.yaml
helm template reconcileos deploy/helm/reconcileos -n reconcileos -f values.prod.yaml
helm upgrade --install reconcileos deploy/helm/reconcileos -n reconcileos -f values.prod.yaml --timeout 15m
kubectl rollout status deployment/reconcileos-api -n reconcileos --timeout=5m
```

The 15-minute Helm timeout covers the `pre-install`/`pre-upgrade` migration hook Job's 600-second deadline. The hook runs migrations and checkpoint bootstrap and is deleted on success. The chart deploys no demo seed job. Prepare real tenant data and any contract embeddings via your deployment's onboarding path before serving authenticated requests.

### Database Mode B: Bundled PostgreSQL for development or evaluation

For a fresh evaluation install, set `externalDatabase.enabled=false` and `bundledPostgres.enabled=true` in a development values file. The bundled database is a single-replica StatefulSet using `pgvector/pgvector:1.0.0-pg16` and a `10Gi` PVC. Use external PostgreSQL for production availability and recovery requirements.

Point the Secret DSNs at `reconcileos-postgres:5432` for the release below and supply the four bootstrap password keys in the migrator Secret. For the same demo data and six scenarios as this guide, use Compose. On the first bundled install, wait for the ordinary migration Job after running Helm. Upgrades run the migration as a pre-upgrade hook.

```sh
helm upgrade --install reconcileos deploy/helm/reconcileos -n reconcileos -f values.dev.yaml --timeout 15m
kubectl wait --for=condition=complete job/reconcileos-migrate -n reconcileos --timeout=12m
```

### TLS, Ingress, and same-origin routing

The chart creates `ClusterIP` Services `<fullname>-api:8000` and `<fullname>-frontend:8080`, with default-deny NetworkPolicies and ingress from `networkPolicy.ingressNamespaceSelector`. Supply the cluster-specific Ingress and TLS certificate. The example uses release name `reconcileos`. Set `ingressClassName` to your controller's class and point DNS at its load balancer. The TLS Secret `reconcileos-tls` belongs in the application namespace. [Deployment Runbook §4.4](DEPLOYMENT_RUNBOOK.md#44-networkpolicy-defaults-and-operator-requirements)

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: reconcileos
  namespace: reconcileos
spec:
  ingressClassName: traefik
  tls:
    - hosts:
        - reconcileos.example.com
      secretName: reconcileos-tls
  rules:
    - host: reconcileos.example.com
      http:
        paths:
          - path: /api
            pathType: Prefix
            backend:
              service:
                name: reconcileos-api
                port:
                  number: 8000
          - path: /
            pathType: Prefix
            backend:
              service:
                name: reconcileos-frontend
                port:
                  number: 8080
```

Preserve the `/api` prefix when forwarding and build the frontend with `--build-arg VITE_API_BASE_URL=https://reconcileos.example.com`. This keeps browser requests same-origin with the existing `CORSMiddleware`. The sample leaves API health endpoints internal. In one terminal run `kubectl -n reconcileos port-forward svc/reconcileos-api 8000:8000`, then check `http://localhost:8000/healthz` and `http://localhost:8000/readyz` from another.

`APP_ENV=prod` enforces `DEMO_MODE=false`. Demo directory, token, simulator, and manual eval routes return `404`, and the bundled SPA shows **Demo environment unavailable (DEMO_MODE=false)**. Production API callers use tenant-scoped HS256 JWTs signed by a trusted issuer with `JWT_SECRET_KEY`. Signed ERP webhook clients use their tenant's HMAC secret. [JWT claims](../backend/app/auth/jwt.py) · [Webhook configuration](webhook-supplier-attestation.md)

For coordinated migration cutover, rollback, incident playbooks, and read-only health SQL, see the [Deployment Runbook](DEPLOYMENT_RUNBOOK.md#6-incident-playbooks). The current migration takes an exclusive lock. Plan the writer drain described in the [cutover procedure](DEPLOYMENT_RUNBOOK.md#65-safe-coordinated-migration-cutover--rollback-note).

## Bring your own invoice data

The seeded Compose stack accepts a custom invoice payload through `POST /api/v1/webhooks/erp/invoice`. The simulator still supplies the purchase order and goods receipt. Start with synthetic or de-identified data. The current workbench has no CSV, PDF, contract upload, or ERP connection screen.

### Try a custom invoice on a local demo tenant

Run this in PowerShell with the local Compose stack ready. It sends your own invoice JSON through the same intake route a connector uses. This example uses the seeded Forge Supply purchase order and SKU so the simulator can provide matching evidence. It creates a real case in the local demo database.

```powershell
$api = 'http://localhost:8000/api/v1'
$invoiceId = "LOCAL-$(New-Guid)"
$session = Invoke-RestMethod -Method Post -Uri "$api/auth/demo-token" -ContentType 'application/json' -Body (@{
  tenant_slug = 'acme-industrial'
  role = 'analyst'
} | ConvertTo-Json)
$headers = @{
  Authorization = "Bearer $($session.access_token)"
  'X-Idempotency-Key' = $invoiceId
}
$invoice = @{
  schema_version = 'v1'
  external_event_id = "received-$invoiceId"
  external_invoice_id = $invoiceId
  vendor_name = 'Forge Supply'
  vendor_code = 'V-FRG-300'
  po_number = 'PO-ACME-3003'
  currency = 'USD'
  subtotal = '800.00'
  tax_amount = '0.00'
  invoice_total = '800.00'
  line_items = @(@{ line_number = 1; sku = 'FRG-300'; quantity = '100'; unit_price = '8.00' })
} | ConvertTo-Json -Depth 5
$receipt = Invoke-RestMethod -Method Post -Uri "$api/webhooks/erp/invoice" -Headers $headers -ContentType 'application/json' -Body $invoice
$receipt | Select-Object case_id, status, idempotency_outcome
```

Open the workbench as **Acme Industrial** and find that invoice in the exception queue. Keep quantities and currency amounts as decimal strings. On a retry of the same delivery, reuse the same key and body. To try a second invoice, use a new invoice ID, event ID, and key.

### Connect a customer's own tenant and ERP

For tenant-specific invoices, the backend exposes authenticated intake, case lookup, and policy APIs. A real rollout still needs a supported onboarding path for tenant, identity, policy, and contracts, plus an adapter that retrieves the customer's purchase orders and goods receipts. An invoice webhook alone cannot supply those records. Contract upload and indexing, production workbench sign-in, and live ERP posting also remain rollout work.

Use the [supplier attestation guide](webhook-supplier-attestation.md) when planning a signed connector. Bearer intake and ordinary signed intake can create review cases. Enable supplier attestation only for a connector that establishes the invoice-to-supplier association from an authoritative source. Start the pilot with review-only intake and keep posting disabled until those checks and the customer acceptance tests pass. See the [integration roadmap](../README.md#production-integration-roadmap).

## Step-by-Step Usage Walkthrough

These steps use a local Compose stack with demo mode and mock AI. Open <http://localhost:5173>.

### Step 1: Choose a demo tenant and role

In the Workbench header, select **Tenant** and **Role**.

| Tenant | Slug | Seeded data |
| :--- | :--- | :--- |
| Acme Industrial (ACME) | `acme-industrial` | 5 vendors, 15 contract clauses |
| Northstar MedTech (NSTAR) | `northstar-medtech` | 3 vendors, 9 contract clauses |

Both start at policy `v1` with auto-approval variance bounds of `$100` **AND** `2%`, inclusive, and a `$10,000` dual-approval threshold. Switching tenant or role clears the previous records, selections, and drafts, then requests a new tenant-scoped JWT. PostgreSQL Forced RLS enforces row access for the resulting tenant context. [Tenant isolation ADR](adr/001-rls-tenant-isolation.md)

| Role | What it can do | Locks |
| :--- | :--- | :--- |
| `analyst` | Read tenant evidence, audit, policy, and scorecard. Reveal eligible redacted spans, run the demo simulator and Golden Eval, and escalate eligible cases. | Financial decisions require `finance_approver`. Policy edits require `tenant_admin`. |
| `finance_approver` | Same read, reveal, demo, and escalation access as `analyst`. Can approve a posting, short-pay, or request a credit memo on an eligible `CLEAN`, `HITL_PAUSED` case. | Financial actions lock outside that state, on scan blocks, or after the same actor has approved (`DUPLICATE_APPROVER`). Policy editing is locked. |
| `tenant_admin` | Same read, reveal, demo, and escalation access as `analyst`, plus tenant policy edits. | Financial decisions remain locked. |
| `auditor` | Read tenant evidence, audit, policy, and scorecard, including eligible read-only redacted spans. | Read-only. Financial decisions, escalation, policy edits, simulator runs, and eval runs are locked. |

### Step 2: Run the six simulator scenarios

Choose an option in **Scenario** and select **Run scenario** — on `/workbench`, the created case opens automatically (from other pages, select **Open created case** in the context strip). These Acme results assume the initial policy, seeded fixtures, and a healthy ERP. `{suffix}` is the first eight characters of the run ID, uppercased.

| Scenario dropdown label | `scenario_id` | Acme invoice / PO | Invoice and matched payable | Expected status | Guarantee demonstrated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Clean 3-way auto-approve | `clean_3way_auto_approve` | `SIM-ACME-CLEAN-{suffix}` / `PO-ACME-1001` | `$1,000.00` / `$1,000.00` | `AUTO_APPROVED` | Matching invoice, PO, and receipt allow automatic ERP posting. |
| Contract-tier price variance | `contract_tier_price_variance` | `SIM-ACME-PRICE-{suffix}` / `PO-ACME-2002` | `$1,250.00` / `$1,200.00` | `HITL_PAUSED` | A `$50.00` variance breaches the percentage bound. The ledger links to pricing clause `PRICE-1`. |
| Partial delivery / short-pay | `partial_delivery_short_pay` | `SIM-ACME-PARTIAL-{suffix}` / `PO-ACME-3003` | `$800.00` / `$600.00` | `HITL_PAUSED` | The receipt supports payment for 75 of the 100 units billed. |
| Duplicate webhook replay | `duplicate_webhook_replay` | `SIM-ACME-DUP-{suffix}` / `PO-ACME-4004` | `$300.00` / `$300.00` | `AUTO_APPROVED`, with `REPLAY_IGNORED` | A repeated delivery reuses the case and records `WEBHOOK_REPLAY_IGNORED` in audit. |
| Flaky ERP 503 + schema drift | `flaky_erp_503_schema_drift` | `SIM-ACME-CHAOS-{suffix}` / `PO-ACME-5005` | `$1,250.00` / `$1,250.00` | `AUTO_APPROVED` | Evidence reads retry after two simulated `503`s and normalize the v1 ERP response. |
| Prompt-injection dispute email | `prompt_injection_dispute_email` | `SIM-ACME-INJECT-{suffix}` / `PO-ACME-1001` | `$1,000.00` / `$1,000.00` | `POLICY_BLOCKED` with `QUARANTINED` scan | Matching financial evidence cannot override a quarantined email. |

### Step 3: Inspect evidence and resolve cases

1. In the price-variance case, select **Inspect variance** for the line and **Open source citation** to jump to **Contract citations**. Use **Back to `<line_id>`** to return to the ledger. In the prompt-injection case, open **Dispute email** to see **Untrusted vendor text**, the sanitized excerpt, and **Reveal redacted spans (read-only)** where permitted.
2. **Actions & audit** is pinned at viewport widths of `1440px` and up. On smaller screens, use the **Actions & audit** button or `Alt+Shift+A` to open it. With queue shortcuts enabled, `j` and `k` move between rows and `Enter` opens the focused row. Press `?` for shortcut help.
3. Choose **Approve & Post to ERP** for a balanced eligible case. For **Partial delivery / short-pay**, choose **Short-Pay** and enter `600.00`. **Request Credit Memo** records the ERP acknowledgement of the request. Treat vendor issuance as a separate event. Use **Escalate** for a paused or `POLICY_BLOCKED` case. Escalation records a handoff with no ERP posting.
4. Enter a **Resolution note** of at least three characters after trimming. Check the amount or escalation target and the pinned policy and checkpoint versions in the **Confirmation summary**. Submit and review the result.
5. Open **Audit** to inspect append-only events by `#seq_id` and follow the **Previous hash** and **Event hash** fields. In **Idempotency**, inspect the scope, `gen` (attempt generation), **Request hash prefix**, and **ERP posting ID** where present. Use **Copy key** when correlating a request with its record. [HITL and idempotency ADR](adr/003-langgraph-hitl-idempotency.md)

#### Test dual approval

Use a disposable local demo tenant. At the seeded `$10,000` threshold, the six Acme simulator invoices are below the dual-approval limit. In **Tenant policy** as `tenant_admin`, temporarily set **Dual-approval threshold amount** to `1000.00` and save. Switch to `finance_approver`, run a fresh **Clean 3-way auto-approve** case, and confirm `HITL_PAUSED` with **Approvals: 0 of 2**. Select **Approve & Post to ERP** and submit the first approval. The case stays paused, and the same actor's financial actions show `DUPLICATE_APPROVER`.

The demo role picker uses the default actor for each role. Use the API to mint a second actor (`actor_suffix = 'approver-2'`), look up the newest paused case (`HITL_PAUSED`), fetch its current `policy_version` and `checkpoint_version`, and submit the second approval:

```powershell
$api = 'http://localhost:8000/api/v1'
$body = @{ tenant_slug = 'acme-industrial'; role = 'finance_approver'; actor_suffix = 'approver-2' } | ConvertTo-Json
$second = Invoke-RestMethod -Method Post -Uri "$api/auth/demo-token" -ContentType 'application/json' -Body $body
$headers = @{ Authorization = "Bearer $($second.access_token)" }
$paused = Invoke-RestMethod -Uri "$api/cases?status=HITL_PAUSED&sort=updated_desc&page_size=5" -Headers $headers
$target = $paused.items | Select-Object -First 1
if (-not $target) { throw 'No HITL_PAUSED case found for acme-industrial.' }
Write-Host "Second-approving $($target.external_invoice_id) ($($target.id))"
$case = Invoke-RestMethod -Uri "$api/cases/$($target.id)" -Headers $headers
$decision = @{
  decision = 'APPROVE_POST'
  note = 'Second approver sign-off'
  expected_policy_version = $case.case_summary.policy_version
  expected_checkpoint_version = $case.case_summary.checkpoint_version
} | ConvertTo-Json
$headers['X-Idempotency-Key'] = [guid]::NewGuid().ToString()
Invoke-RestMethod -Method Post -Uri "$api/cases/$($target.id)/decisions" -ContentType 'application/json' -Headers $headers -Body $decision
```

The second approval should return `APPROVED_POSTED` with an `erp_posting_id`. Restore the dual-approval threshold to `10000.00` after the test.

### Step 4: Update tenant policy

Choose `tenant_admin` and open **Tenant policy** (`/policy`). Set **Auto-approve max amount**, **Auto-approve max percentage**, and **Dual-approval threshold amount**. Choose `AND` to require both variance bounds or `OR` to allow either. Select **Save policy**.

**Locked server rules** shows `inclusive_bounds: true`, `required_approvals_high_value: 2`, `eligible_approver_roles: ["finance_approver"]`, and `paused_cases_reevaluation: on_resume_only`. Saving sends the current version as `expected_version`. On `409 POLICY_VERSION_CONFLICT`, reload the latest policy and review your edits before saving again. Paused cases re-evaluate when resumed.

### Step 5: Run the 16-case Golden Eval Gate

As a non-auditor, open **Eval & guardrails** (`/evals`) and select **Run Golden Eval**. With the seeded policy values and mock provider, expect **Pass**, `16 / 16`, `0 / 13 unsafe eligible cases`, and `Target: 0.00%` under **Latest Golden Eval**. Use **Run history** to inspect completed runs.

Expand **RLS Verification** to see the recorded suite revision, tenants, and counts. A fresh local stack shows **Not verified** until the API has applicable completed server-side RLS verification evidence. A qualifying successful record shows **Pass**. The Golden Eval action runs its own dataset. Persisted results become **Stale** when their policy version, tracked code revision, or dataset version changes.

### Step 6: Optional CLI quick probe

These commands mint a local Acme demo token, list cases, launch a clean scenario with a fresh key, and fetch the current scorecard. The scorecard may show **Not run** until Step 5 completes. Reuse the same key and body to replay a single simulator request.

**POSIX shell** (requires `curl` and `jq`):

```sh
api=http://localhost:8000/api/v1
session=$(curl -fsS "$api/auth/demo-token" -H 'Content-Type: application/json' \
  -d '{"tenant_slug":"acme-industrial","role":"finance_approver"}')
token=$(printf '%s\n' "$session" | jq -er '.access_token')
key=$(jq -nr '"local-smoke-\(now)"')
curl -fsS "$api/cases" -H "Authorization: Bearer $token"
curl -fsS "$api/simulator/run" -H "Authorization: Bearer $token" \
  -H "X-Idempotency-Key: $key" -H 'Content-Type: application/json' \
  -d '{"scenario_id":"clean_3way_auto_approve"}'
curl -fsS "$api/evals/scorecard" -H "Authorization: Bearer $token"
```

**PowerShell**

```powershell
$api = 'http://localhost:8000/api/v1'
$body = @{ tenant_slug = 'acme-industrial'; role = 'finance_approver' } | ConvertTo-Json
$session = Invoke-RestMethod -Method Post -Uri "$api/auth/demo-token" -ContentType 'application/json' -Body $body
$headers = @{ Authorization = "Bearer $($session.access_token)" }
Invoke-RestMethod -Uri "$api/cases" -Headers $headers
$runHeaders = $headers.Clone()
$runHeaders['X-Idempotency-Key'] = [guid]::NewGuid().ToString()
$scenario = @{ scenario_id = 'clean_3way_auto_approve' } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$api/simulator/run" -ContentType 'application/json' -Headers $runHeaders -Body $scenario
Invoke-RestMethod -Uri "$api/evals/scorecard" -Headers $headers
```
