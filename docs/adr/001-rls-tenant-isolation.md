# ADR-001: PostgreSQL Forced Row-Level Security for Multi-Tenant Isolation

- **Status:** Accepted
- **Date:** 2026-12-19
- **Scope:** ReconcileOS backend (`backend/`), database bootstrap (`postgres/init/01-roles-and-extensions.sh`), Alembic revisions `0001`–`0007` (`backend/alembic/versions/`)

## Context

ReconcileOS processes invoice exceptions, vendor contracts, dispute emails, audit history and ERP write intents for multiple customers in one deployment. The service is a FastAPI + LangGraph application on PostgreSQL 16 with `pgvector`; the same database holds relational records, a `vector(384)` HNSW index for contract retrieval, the LangGraph checkpoint store, and the ERP idempotency ledger.

Tenant isolation cannot depend on each query author remembering to append `WHERE tenant_id = ...`. Any missed predicate in a list endpoint, retrieval JOIN, audit query or background workflow becomes a cross-tenant data leak. At the same time, the runtime needs database connection pooling, a single schema for migrations, and a checkpoint store that must never be able to read business tables.

The threat model covers:

- A bug in application-layer filtering (missing or wrong `WHERE` clause).
- A pooled connection carrying tenant context from one request to another.
- A compromised or misconfigured deploy where the API process gets DDL/owner privileges or `BYPASSRLS`.
- The checkpoint role reading or writing `public` business tables.
- A migration or readiness path running with an overly broad runtime role.

## Decision

We enforce tenant isolation in PostgreSQL itself with a four-role model, `ENABLE` + `FORCE ROW LEVEL SECURITY` on every tenant-owned table, and transaction-local tenant context set by the application through a single session helper.

### 1. Four-role database model

Defined in `postgres/init/01-roles-and-extensions.sh` (run by the `pgvector/pgvector:1.0.0-pg16` image at first database initialization):

| Role | Attributes | Ownership / privileges | Who uses it |
| :--- | :--- | :--- | :--- |
| `reconcileos_owner` | `NOLOGIN NOSUPERUSER BYPASSRLS` | Owns schema `public`, schema `langgraph_cp`, and all tables/functions/sequences created by migrations and checkpoint bootstrap. Its `BYPASSRLS` attribute overrides `FORCE ROW LEVEL SECURITY` on those objects | Reached only through `SET ROLE reconcileos_owner` by the migrator role; never logs in directly |
| `reconcileos_migrator` | `LOGIN NOSUPERUSER NOBYPASSRLS` | Member of `reconcileos_owner` (`GRANT reconcileos_owner TO reconcileos_migrator`), so `SET ROLE reconcileos_owner` gives it the table owner's `BYPASSRLS` for Alembic and checkpoint DDL/bootstrap | Compose `migrate` service and Kubernetes migration job only |
| `reconcileos_app` | `LOGIN NOSUPERUSER NOBYPASSRLS` | `USAGE` on `public`; `SELECT, INSERT, UPDATE` on the six mutable tenant tables; `SELECT, INSERT` on `audit_events` and `erp_intent_owners`; `SELECT` on `alembic_version` and `protocol_installation`; `USAGE, SELECT` on `audit_events_seq_id_seq`; `EXECUTE` on `public.get_demo_tenants()` | FastAPI runtime (`DATABASE_URL_APP`) |
| `reconcileos_checkpoint` | `LOGIN NOSUPERUSER NOBYPASSRLS` | `USAGE` on `langgraph_cp`; `SELECT, INSERT, UPDATE, DELETE` on the four LangGraph tables and `USAGE, SELECT` on its sequences. No privileges on `public` tables, sequences or owner functions | `AsyncPostgresSaver` runtime (`DATABASE_URL_CHECKPOINT` with `search_path=langgraph_cp`) |

`public` and `langgraph_cp` are owned by `reconcileos_owner`. `REVOKE ALL ON SCHEMA public FROM PUBLIC` removes default `CREATE` access; `langgraph_cp` is revoked from `PUBLIC` and `reconcileos_app` at bootstrap. The checkpoint role's grants are applied by `backend/app/db/bootstrap_checkpoints.py` after `AsyncPostgresSaver.setup()` runs under `SET ROLE reconcileos_owner`.

Credentials are separated per role in `.env.example` and `docker-compose.yml` (`POSTGRES_PASSWORD`, `MIGRATOR_DB_PASSWORD`, `APP_DB_PASSWORD`, `CHECKPOINT_DB_PASSWORD`). `DATABASE_URL_MIGRATOR` and `DATABASE_URL_CHECKPOINT_DDL` are consumed only by migration/bootstrap paths; runtime configuration only needs `DATABASE_URL_APP` and `DATABASE_URL_CHECKPOINT`.

### 2. Tenant-scoped tables and forced policies

Alembic revision `0001_initial_schema_rls` creates the seven tenant tables and applies the canonical policy template to each. Revision `0004_erp_intent_owners` adds the eighth table (`erp_intent_owners`) with the same template.

Every tenant-owned table (`tenant_policies`, `contracts`, `contract_chunks`, `exception_cases`, `idempotency_records`, `audit_events`, `eval_runs`, `erp_intent_owners`) receives:

```sql
ALTER TABLE public.<table_name> ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.<table_name> FORCE ROW LEVEL SECURITY;

CREATE POLICY <table_name>_tenant_scope ON public.<table_name>
  FOR ALL TO reconcileos_app
  USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
  WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid);
```

- `FORCE ROW LEVEL SECURITY` applies the policy to the table owner only when that owner does not bypass RLS. Here all tenant tables are owned by `reconcileos_owner`, whose `BYPASSRLS` attribute overrides `FORCE ROW LEVEL SECURITY`; `reconcileos_migrator` is a member of `reconcileos_owner` and uses `SET ROLE reconcileos_owner` for DDL. Forced RLS therefore enforces tenant isolation on the runtime role `reconcileos_app` (`NOSUPERUSER NOBYPASSRLS`), not on the owner or migrator. Revision `0003_policy_invariants` explicitly runs `NO FORCE ROW LEVEL SECURITY` inside its transaction while repairing historical policy rows, then re-enables `FORCE` before commit; that toggle is migration hygiene and is not what stops the owner path from bypassing RLS.
- An unset or empty `app.current_tenant_id` becomes `NULL`; the equality predicate is never true, so both reads and writes are denied for `reconcileos_app`.
- `tenants` is not tenant-scoped (it is the tenant directory). `REVOKE ALL ON public.tenants FROM PUBLIC, reconcileos_app` removes direct access; demo auth uses the `SECURITY DEFINER` function `public.get_demo_tenants()` that returns only `(id, slug, short_code, name)` ordered by slug.
- `audit_events` is append-only for the app role: only `SELECT, INSERT` are granted (`UPDATE`, `DELETE`, `TRUNCATE` are denied), while hash-chain fields are computed in `backend/app/services/audit_service.py`.

### 3. Transaction-local tenant context and pool safety

All tenant SQL goes through `tenant_session(tenant_id)` in `backend/app/db/session.py`:

```python
async with factory() as session, session.begin():
    await session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": tid}
    )
    await session.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
    yield session
```

- `set_config(..., true)` is transaction-local: the value is discarded on `COMMIT` or `ROLLBACK`, so a pooled connection cannot leak tenant context into the next request.
- `SET LOCAL hnsw.iterative_scan = 'strict_order'` is also transaction-local and makes the shared `pgvector` HNSW index scan return ordered, filtered candidates under RLS instead of silently under-returning when a tenant filter excludes most rows. The hybrid retrieval query in `backend/app/integrations/retrieval.py` additionally filters `cc.tenant_id = :tid` on both the vector and lexical branches before Reciprocal Rank Fusion.
- Services that touch idempotency and case rows hold the tenant transaction open across the required sequence (for example `reserve_erp_intent` locks the policy row `FOR SHARE`, checks the case/intake fence, and reserves the ERP intent in one tenant transaction before any remote ERP I/O).

### 4. `langgraph_cp` schema isolation

LangGraph checkpoint state lives in its own schema and role:

- `DATABASE_URL_CHECKPOINT` connects as `reconcileos_checkpoint` with `options=-csearch_path%3Dlanggraph_cp`.
- `checkpoint_saver()` (`backend/app/db/checkpoint.py`) opens a dedicated `psycopg` `AsyncConnection` with `autocommit=True`, `prepare_threshold=0`, `row_factory=dict_row`, executes `SET search_path TO langgraph_cp, pg_catalog`, and verifies the role with `verify_checkpoint_role_privileges` before constructing `AsyncPostgresSaver`.
- DDL bootstrap (`checkpoint_saver(ddl=True)`) uses `DATABASE_URL_CHECKPOINT_DDL` as `reconcileos_migrator`, executes `SET ROLE reconcileos_owner`, runs `setup()`, then grants `USAGE` on the schema, DML on the four checkpoint tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`) and sequence access to `reconcileos_checkpoint`.
- The checkpoint role cannot read `public` tables, sequences or `reconcileos_owner` functions, cannot create in `public`, does not own objects, and is not a member of the other three roles. The app role is symmetrically denied any privilege or object access in `langgraph_cp`.

Checkpoint rows are keyed by workflow `thread_id` (`tenant:{tenant_id}:case:{case_id}`), not by a database RLS column. Application callers must authenticate the principal and resolve the tenant/case before reading or resuming a checkpoint; the thread ID is an identifier, not authorization.

### 5. Startup and readiness guards

The runtime continuously detects privilege drift instead of trusting bootstrap state:

- **Startup (`backend/app/main.py` lifespan):** `verify_app_role_privileges(engine)` runs before serving and validates database role/table/column privileges. It raises `RuntimeError("Unsafe application database role")` if `current_user <> 'reconcileos_app'`, if the role is superuser or has `BYPASSRLS`, is a member of `reconcileos_owner`/`reconcileos_migrator`/`reconcileos_checkpoint`, has `USAGE`/`CREATE` on `langgraph_cp` or object access there (tables, sequences or columns), has `CREATE` on `public`, holds excess table or column privileges in `public` (for example `DELETE`/`TRUNCATE`/`REFERENCES`/`TRIGGER` on mutable tables, `UPDATE`/`DELETE`/`TRUNCATE` on append-only tables, any write privilege on `alembic_version`/`protocol_installation`, or any access to other public tables), holds excess sequence privileges, or owns objects in either schema. Startup rejects unsafe roles and excess grants only; it does not check missing required grants, forced-RLS flags, migrations, triggers, the installation epoch, or checkpoint storage (`verify_app_storage_ready` and checkpoint checks run only on `/readyz`). The lifespan then initializes the configured LLM/embedding providers.
- **`GET /readyz` (`backend/app/main.py`):** repeats `verify_app_role_privileges` and then `verify_app_storage_ready(engine)` (`backend/app/db/engine.py`), which validates the Alembic head revision, storage, forced RLS flags and trigger/column/epoch metadata (details below), then opens a runtime checkpoint saver and runs `verify_checkpoint_storage_ready` (`backend/app/db/checkpoint.py`). Any failure returns HTTP `503` (`Service not ready` -> standard error envelope `error_code: HTTP_503`). `/healthz` remains a process liveness probe.
- **`verify_app_storage_ready`** checks:
  - `vector` extension exists;
  - `public.alembic_version` contains exactly `["0007_protocol_installation"]`;
  - exactly one `tenants` table exists and `protocol_installation` is readable with one singleton row (`singleton = true`, non-null `epoch`);
  - the six mutable tables have `relrowsecurity`, `relforcerowsecurity`, and `SELECT/INSERT/UPDATE`; `audit_events` and `erp_intent_owners` have `relrowsecurity`, `relforcerowsecurity`, and `SELECT/INSERT`;
  - the dependency boundary from revisions `0005`/`0006` is live: constraint trigger `erp_intent_owner_required` (`AFTER INSERT`, `DEFERRABLE INITIALLY DEFERRED`) calling `public.check_erp_intent_owner()`, non-deferrable `BEFORE UPDATE` trigger `erp_intent_identity_immutable` calling `public.guard_erp_intent_identity()`, `attempt_generation NOT NULL`, and nullable `erp_writer_protocol integer` with no default;
  - sequence privileges on `audit_events_seq_id_seq`, `EXECUTE` on `get_demo_tenants()`, and live `SELECT` probes against `exception_cases`, `idempotency_records` and `protocol_installation` (with `idempotency_records` read before the epoch row to preserve migration lock ordering).
- **`verify_checkpoint_role_privileges`** inspects `current_user`, `rolsuper`, `rolbypassrls`, role memberships, `public` schema/table/sequence/function access, `langgraph_cp` ownership and `CREATE`. **`verify_checkpoint_storage_ready`** requires `USAGE` on `langgraph_cp`, DML on the four checkpoint tables, sequence access, and `max(checkpoint_migrations.v) >= len(AsyncPostgresSaver.MIGRATIONS) - 1`, plus zero-row column probes.

Non-local environments reject development/placeholder database passwords at settings load (`backend/app/config.py`), and production also forbids `DEMO_MODE=true`.

## Architecture

```
FastAPI process (reconcileos_app)
  ├─ engine: postgresql+psycopg://reconcileos_app  ──► public schema
  │     tenant_session():
  │       BEGIN
  │       SELECT set_config('app.current_tenant_id', :tid, true)
  │       SET LOCAL hnsw.iterative_scan = 'strict_order'
  │       tenant SQL (RLS applied by PostgreSQL)
  │       COMMIT/ROLLBACK  (context discarded)
  └─ checkpoint_saver() (reconcileos_checkpoint)    ──► langgraph_cp schema
        search_path = langgraph_cp, pg_catalog
        AsyncPostgresSaver (autocommit, strict msgpack)

Migration / bootstrap job (reconcileos_migrator)
  ├─ alembic upgrade head  ── SET ROLE reconcileos_owner ──► public schema DDL
  └─ python -m app.db.bootstrap_checkpoints ── SET ROLE reconcileos_owner ──► langgraph_cp DDL + grants
```

## Alternatives Considered & Trade-offs

| Alternative | Why not chosen | Trade-offs accepted here |
| :--- | :--- | :--- |
| **Application-layer `WHERE tenant_id = :tid` only** | One missed predicate leaks data; retrieval JOINs, audit queries and future endpoints must all remember the filter. Pooled connections and ad-hoc SQL bypass it entirely. | Forced RLS adds policy evaluation overhead and requires every session to set context; tenant isolation still depends on keeping the owner/migrator `BYPASSRLS` credentials off runtime pods (revision `0003` also toggles `NO FORCE`/`FORCE` around its transactional repair). |
| **Database-per-tenant** | Strong isolation but multiplies migrations, connection pools, backup/restore jobs, pgvector indexes and Helm/Azure provisioning per customer. Cross-tenant demo switching and a single scorecard/readiness surface become operationally heavy for the v1 FDE showcase. | Shared-database blast radius is reduced by separate roles and forced RLS, not eliminated: a superuser, compromised `reconcileos_owner`/`reconcileos_migrator` credential (`BYPASSRLS`) can still read all tenants. |
| **Schema-per-tenant** | Requires dynamic Alembic fan-out, `search_path` switching per request, and duplicated vector/checkpoint infrastructure; connection pooling and migration drift become harder to verify. | Single schema keeps one Alembic history and one `alembic_version` check, at the cost of relying on row policies instead of namespace isolation. |
| **Single runtime role with `BYPASSRLS`** | Defeats row policies and makes drift invisible. | We pay the cost of two runtime roles (`reconcileos_app`, `reconcileos_checkpoint`) and a separate migrator role, with readiness checks that fail fast on privilege drift. |

## Security Properties & Operational Limits

- **Guaranteed:** for `reconcileos_app` (`NOSUPERUSER NOBYPASSRLS`), cross-tenant reads return zero rows; `INSERT` or an `UPDATE` that produces a row violating the policy `WITH CHECK` (for example inserting or re-tenanting a row for another tenant) fails with `SQLSTATE 42501`; a cross-tenant `UPDATE` whose `WHERE` clause targets only RLS-invisible rows can affect `0` rows without raising `SQLSTATE 42501`; unset tenant context denies all rows (reads return zero rows, writes are denied); pooled connections do not retain tenant context after commit/rollback; the app role cannot mutate or delete `audit_events`; checkpoint credentials cannot read business tables; API startup rejects unsafe roles and excess grants (role attributes, memberships, schema access, excess table/column/sequence privileges, or object ownership); and `/readyz` additionally validates required grants and forced-RLS flags, head-mismatched or missing migrations, disabled/missing ERP triggers, the protocol installation epoch, and checkpoint storage.
- **Not guaranteed:** protection from a database superuser, `reconcileos_owner` (table owner with `BYPASSRLS`, which overrides `FORCE ROW LEVEL SECURITY`), or `reconcileos_migrator` (member of `reconcileos_owner`, expected to `SET ROLE reconcileos_owner` for DDL); protection inside `langgraph_cp` by tenant (checkpoint rows have no `tenant_id` RLS policy; application authorization precedes checkpoint access); prevention of a caller setting `app.current_tenant_id` to another tenant if application code is compromised; or isolation of `tenants` directory metadata beyond the narrow `get_demo_tenants()` projection.
- **Operational limits:** schema changes must preserve forced RLS and exact grant sets or `/readyz` returns `503`; excess privileges additionally fail API startup with `RuntimeError("Unsafe application database role")`. The shared HNSW index is filtered by `SET LOCAL hnsw.iterative_scan = 'strict_order'`; a future tenant-partitioned index is deferred. Non-local deployments require real passwords or secrets (config rejects dev markers). The checkpoint migration level must be kept in sync with the installed `langgraph-checkpoint-postgres` package version. Owner/migrator credentials carry `BYPASSRLS` and must never be mounted into runtime API or checkpoint pods.

## Verification

| Check | Location | What it proves |
| :--- | :--- | :--- |
| Cross-tenant pool, privilege and append-only test | `backend/tests/test_rls_isolation.py::test_tenant_isolation_pool_and_privileges` (disposable PostgreSQL 16 test database only) | Two tenants see only their own rows through a `pool_size=1` pool, direct unset-context queries return 0 rows, cross-tenant inserts and `audit_events` mutations fail with `SQLSTATE 42501`, `reconcileos_checkpoint` cannot read `public.exception_cases`, and all seven original tenant tables have `relrowsecurity` and `relforcerowsecurity`. |
| Installation epoch and readiness lifecycle | `backend/tests/test_protocol_installation.py` (disposable isolated PostgreSQL 16 test database only; mutates grants/epoch and runs real downgrade/upgrade — never run against a customer or deployment database) | `/readyz` 200 on a healthy migrated database, startup failure on role drift (`GRANT UPDATE ON protocol_installation`), app write denial and checkpoint read denial on `protocol_installation`, missing epoch -> readiness failure, downgrade -> revision mismatch, re-upgrade -> fresh epoch, and concurrent downgrade/readiness lock ordering. |
| Migration and checkpoint bootstrap | `alembic upgrade head`, `python -m app.db.bootstrap_checkpoints`, `alembic check` in `backend/` with migrator/DDL DSNs | Alembic history applies cleanly, checkpoint schema and grants exist, and metadata has no drift. |
| Full suite | `pytest backend/tests -v` (Python 3.12 + PostgreSQL 16 + `vector` extension, disposable test database) | RLS, RBAC, webhook, idempotency, HITL graph, ERP boundary and eval coverage. |

Verified on PostgreSQL 16 with `reconcileos_app` (`NOSUPERUSER NOBYPASSRLS`), `reconcileos_checkpoint`, and `reconcileos_migrator` using the repository init script, migrations and checkpoint bootstrap.
