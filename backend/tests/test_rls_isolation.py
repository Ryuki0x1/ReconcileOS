import asyncio
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from psycopg import AsyncConnection, Error
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.session import tenant_session

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_tenant_isolation_pool_and_privileges(
    integration_urls: dict[str, str],
) -> None:
    app_engine = create_async_engine(
        integration_urls["DATABASE_URL_APP"], pool_size=1, max_overflow=0
    )
    admin_engine = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    cp_url = integration_urls["DATABASE_URL_CHECKPOINT"].replace(
        "postgresql://", "postgresql+psycopg://", 1
    )
    cp_engine = create_async_engine(cp_url)
    ids = [
        {
            "tenant": uuid4(),
            "contract": uuid4(),
            "chunk": uuid4(),
            "case": uuid4(),
            "event": uuid4(),
        }
        for _ in range(2)
    ]
    factory = async_sessionmaker(app_engine, expire_on_commit=False)
    tables = {
        "exception_cases": "case",
        "contracts": "contract",
        "contract_chunks": "chunk",
        "audit_events": "event",
    }
    try:
        async with admin_engine.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            for n, item in enumerate(ids):
                values = {
                    **item,
                    "slug": f"rls-test-{item['tenant']}",
                    "short": str(item["tenant"]),
                    "n": n,
                }
                await conn.execute(
                    text(
                        "INSERT INTO tenants (id, slug, short_code, name) VALUES (:tenant, :slug, :short, :slug)"
                    ),
                    values,
                )
                await conn.execute(
                    text(
                        "INSERT INTO contracts (id, tenant_id, vendor_name, title, version, effective_date) VALUES (:contract, :tenant, 'vendor', 'title', '1', CURRENT_DATE)"
                    ),
                    values,
                )
                await conn.execute(
                    text(
                        "INSERT INTO contract_chunks (id, tenant_id, contract_id, section, clause_id, page_number, char_start, char_end, content) VALUES (:chunk, :tenant, :contract, 's', 'c', 1, 0, 1, 'x')"
                    ),
                    values,
                )
                await conn.execute(
                    text(
                        "INSERT INTO exception_cases (id, tenant_id, external_invoice_id, vendor_name, currency, invoice_total, status, policy_version, workflow_thread_id, injection_status, ledger_json, citations_json, llm_provider) VALUES (:case, :tenant, :slug, 'v', 'USD', 1, 'HITL_PAUSED', 1, :slug, 'CLEAN', '{}'::jsonb, '[]'::jsonb, 'mock')"
                    ),
                    values,
                )
                await conn.execute(
                    text(
                        "INSERT INTO audit_events (event_id, tenant_id, actor_sub, actor_role, action, reason, prev_hash, event_hash) VALUES (:event, :tenant, 'a', 'analyst', 'test', 'test', 'prev', 'hash')"
                    ),
                    values,
                )
        async with app_engine.connect() as conn:
            for table in tables:
                assert (
                    await conn.execute(text(f"SELECT count(*) FROM {table}"))
                ).scalar_one() == 0
        with pytest.raises(DBAPIError) as exc:
            async with app_engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO audit_events (event_id, tenant_id, actor_sub, actor_role, action, reason, prev_hash, event_hash) VALUES (:event, :tenant, 'a', 'analyst', 'test', 'test', 'p', 'h')"
                    ),
                    {"event": uuid4(), "tenant": ids[0]["tenant"]},
                )
        assert getattr(exc.value.orig, "sqlstate", None) == "42501"
        for item, other in ((ids[0], ids[1]), (ids[1], ids[0]), (ids[0], ids[1])):
            async with tenant_session(
                item["tenant"], session_factory=factory
            ) as session:
                for table, key in tables.items():
                    column = "event_id" if table == "audit_events" else "id"
                    result = await session.execute(
                        text(
                            f"SELECT {column} FROM {table} WHERE {column} IN (:own, :other)"
                        ),
                        {"own": item[key], "other": other[key]},
                    )
                    assert result.scalars().all() == [item[key]]
        with pytest.raises(DBAPIError) as exc:
            async with tenant_session(
                ids[0]["tenant"], session_factory=factory
            ) as session:
                await session.execute(
                    text(
                        "INSERT INTO audit_events (event_id, tenant_id, actor_sub, actor_role, action, reason, prev_hash, event_hash) VALUES (:event, :tenant, 'a', 'analyst', 'test', 'test', 'p', 'h')"
                    ),
                    {"event": uuid4(), "tenant": ids[1]["tenant"]},
                )
        assert getattr(exc.value.orig, "sqlstate", None) == "42501"
        for sql in (
            "UPDATE audit_events SET reason = 'changed'",
            "DELETE FROM audit_events",
            "TRUNCATE audit_events",
        ):
            with pytest.raises(DBAPIError) as exc:
                async with tenant_session(
                    ids[0]["tenant"], session_factory=factory
                ) as session:
                    await session.execute(text(sql))
            assert getattr(exc.value.orig, "sqlstate", None) == "42501"
        with pytest.raises(DBAPIError) as exc:
            async with cp_engine.connect() as conn:
                await conn.execute(text("SELECT * FROM public.exception_cases"))
        assert getattr(exc.value.orig, "sqlstate", None) == "42501"
        for rollback in (False, True):
            try:
                async with tenant_session(ids[0]["tenant"], session_factory=factory) as session:
                    await session.execute(text("SELECT count(*) FROM exception_cases"))
                    if rollback:
                        raise RuntimeError("force rollback")
            except RuntimeError:
                assert rollback
            async with app_engine.connect() as conn:
                assert (await conn.execute(text("SELECT count(*) FROM exception_cases"))).scalar_one() == 0
        async with admin_engine.connect() as conn:
            rows = (await conn.execute(text("SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class JOIN pg_namespace ON pg_namespace.oid = relnamespace WHERE nspname = 'public' AND relname = ANY(:tables)"), {"tables": ["tenant_policies", "contracts", "contract_chunks", "exception_cases", "idempotency_records", "audit_events", "eval_runs"]})).all()
            assert len(rows) == 7 and all(row[1] and row[2] for row in rows)
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            for item in ids:
                for table in (
                    "audit_events",
                    "contract_chunks",
                    "exception_cases",
                    "contracts",
                ):
                    await conn.execute(
                        text(f"DELETE FROM public.{table} WHERE tenant_id = :tenant"),
                        item,
                    )
                await conn.execute(
                    text("DELETE FROM public.tenants WHERE id = :tenant"), item
                )
        await app_engine.dispose()
        await admin_engine.dispose()
        await cp_engine.dispose()


async def test_checkpoint_round_trip(integration_urls: dict[str, str]) -> None:
    from langgraph.checkpoint.base import empty_checkpoint

    from app.db.checkpoint import checkpoint_saver

    thread_id = str(uuid4())
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    async with checkpoint_saver() as saver:
        try:
            checkpoint = empty_checkpoint()
            saved = await saver.aput(
                config, checkpoint, {"source": "input", "step": 0, "parents": {}}, {}
            )
            restored = await saver.aget_tuple(saved)
            assert restored is not None
            assert restored.checkpoint["id"] == checkpoint["id"]
        finally:
            await saver.adelete_thread(thread_id)


async def test_checkpoint_writer_lock_contention_and_release(
    integration_urls: dict[str, str],
) -> None:
    from langgraph.checkpoint.base import empty_checkpoint

    from app.db.checkpoint import CheckpointWriterBusy, checkpoint_saver

    thread_id = str(uuid4())
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    with pytest.raises(RuntimeError, match="release on error"):
        async with checkpoint_saver(exclusive_thread_id=thread_id) as saver:
            with pytest.raises(CheckpointWriterBusy):
                async with checkpoint_saver(exclusive_thread_id=thread_id):
                    pytest.fail("same thread acquired twice")
            async with checkpoint_saver(exclusive_thread_id=str(uuid4())):
                pass
            await saver.aput(config, empty_checkpoint(),
                             {"source": "input", "step": 0, "parents": {}}, {})
            raise RuntimeError("release on error")
    async with checkpoint_saver(exclusive_thread_id=thread_id) as saver:
        assert await saver.aget_tuple(config) is not None
        await saver.adelete_thread(thread_id)


async def test_role_guards_reject_migrator(integration_urls: dict[str, str]) -> None:
    from app.db.checkpoint import verify_checkpoint_role_privileges
    from app.db.engine import verify_app_role_privileges

    engine = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    try:
        with pytest.raises(RuntimeError):
            await verify_app_role_privileges(engine)
        url = integration_urls["DATABASE_URL_MIGRATOR"].replace("postgresql+psycopg://", "postgresql://", 1)
        async with await AsyncConnection.connect(url) as conn:
            with pytest.raises(RuntimeError):
                await verify_checkpoint_role_privileges(conn)
    finally:
        await engine.dispose()


async def test_atomic_idempotency(integration_urls: dict[str, str]) -> None:
    from app.db.idempotency_store import (
        complete_idempotency_record,
        reconcile_unknown_record,
        reserve_idempotency_key,
    )

    app_engine = create_async_engine(integration_urls["DATABASE_URL_APP"])
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    factory = async_sessionmaker(app_engine, expire_on_commit=False)
    tenant = uuid4()
    payload = {"amount": "1.00"}
    try:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(text("INSERT INTO tenants (id, slug, short_code, name) VALUES (:id, :slug, :slug, :slug)"), {"id": tenant, "slug": str(tenant)})
        async def reserve(body):
            return await reserve_idempotency_key(tenant, "erp", "key", body, session_factory=factory)
        results = await asyncio.gather(reserve(payload), reserve(payload))
        assert sorted(result["action"] for result in results) == ["CONFLICT_IN_FLIGHT", "PROCEED_NEW"]
        assert (await reserve({"amount": "2.00"}))["action"] == "CONFLICT_PAYLOAD_MISMATCH"
        await complete_idempotency_record(tenant, "erp", "key", payload, "UNKNOWN", attempt_generation=1, session_factory=factory)
        assert (await reserve(payload))["action"] == "RECONCILE_UNKNOWN"
        await reconcile_unknown_record(tenant, "erp", "key", payload, "ACCEPTED", attempt_generation=1, erp_posting_id="posting", session_factory=factory)
        assert (await reserve(payload))["action"] == "REPLAY_RETURN_EXISTING"
    finally:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(text("DELETE FROM idempotency_records WHERE tenant_id = :tenant"), {"tenant": tenant})
            await conn.execute(text("DELETE FROM tenants WHERE id = :tenant"), {"tenant": tenant})
        await app_engine.dispose()
        await admin.dispose()


async def test_api_smoke(integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings
    from app.db.engine import get_engine
    from app.main import app

    for name, value in integration_urls.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("JWT_SECRET_KEY", "test-signing-key-32-bytes-minimum!!")
    monkeypatch.setenv("LEGACY_ERP_API_KEY", "test-erp-key")
    get_settings.cache_clear()
    get_engine.cache_clear()
    try:
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api"
        ) as client:
            assert (await client.get("/healthz")).json() == {"status": "ok", "service": "reconcileos_api"}
            response = await client.get("/readyz")
            assert response.status_code == 200 and response.json() == {"status": "ready"}
            async def unavailable(conn):
                raise RuntimeError("checkpoint storage missing")
            monkeypatch.setattr("app.main.verify_checkpoint_storage_ready", unavailable)
            assert (await client.get("/readyz")).status_code == 503
    finally:
        get_settings.cache_clear()
        get_engine.cache_clear()


async def test_idempotency_attempt_fencing(integration_urls: dict[str, str]) -> None:
    from app.db.idempotency_store import (
        complete_idempotency_record,
        reconcile_unknown_record,
        reserve_idempotency_key,
    )

    engine = create_async_engine(integration_urls["DATABASE_URL_APP"])
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    tenant = uuid4()
    payload = {"amount": "1.00"}
    try:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(text("INSERT INTO tenants (id, slug, short_code, name) VALUES (:id, :slug, :slug, :slug)"), {"id": tenant, "slug": str(tenant)})
        first = await reserve_idempotency_key(tenant, "erp", "key", payload, session_factory=factory)
        assert first["attempt_generation"] == 1
        await complete_idempotency_record(tenant, "erp", "key", payload, "FAILED", attempt_generation=1, session_factory=factory)
        retry = await reserve_idempotency_key(tenant, "erp", "key", payload, session_factory=factory)
        assert retry["attempt_generation"] == 2 and retry["record"]["outcome"] == "IN_FLIGHT"
        with pytest.raises(RuntimeError, match="stale generation"):
            await complete_idempotency_record(tenant, "erp", "key", payload, "ACCEPTED", attempt_generation=1, session_factory=factory)
        async with tenant_session(tenant, session_factory=factory) as session:
            row = (await session.execute(text("SELECT outcome, attempt_generation FROM idempotency_records WHERE tenant_id = :tenant"), {"tenant": tenant})).one()
            assert tuple(row) == ("IN_FLIGHT", 2)
        await complete_idempotency_record(tenant, "erp", "key", payload, "UNKNOWN", attempt_generation=2, session_factory=factory)
        with pytest.raises(RuntimeError, match="stale generation"):
            await reconcile_unknown_record(tenant, "erp", "key", payload, "ACCEPTED", attempt_generation=1, session_factory=factory)
        async with tenant_session(tenant, session_factory=factory) as session:
            row = (await session.execute(text("SELECT outcome, attempt_generation FROM idempotency_records WHERE tenant_id = :tenant"), {"tenant": tenant})).one()
            assert tuple(row) == ("UNKNOWN", 2)
    finally:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(text("DELETE FROM idempotency_records WHERE tenant_id = :tenant"), {"tenant": tenant})
            await conn.execute(text("DELETE FROM tenants WHERE id = :tenant"), {"tenant": tenant})
        await engine.dispose()
        await admin.dispose()


async def test_swapped_roles_and_checkpoint_grant_drift(integration_urls: dict[str, str]) -> None:
    from app.db.checkpoint import (
        verify_checkpoint_role_privileges,
        verify_checkpoint_storage_ready,
    )
    from app.db.engine import verify_app_role_privileges

    cp_url = integration_urls["DATABASE_URL_CHECKPOINT"]
    app_url = integration_urls["DATABASE_URL_APP"].replace("postgresql+psycopg://", "postgresql://", 1)
    cp_engine = create_async_engine(cp_url.replace("postgresql://", "postgresql+psycopg://", 1))
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    try:
        with pytest.raises(RuntimeError):
            await verify_app_role_privileges(cp_engine)
        async with await AsyncConnection.connect(app_url) as conn:
            with pytest.raises(RuntimeError):
                await verify_checkpoint_role_privileges(conn)
            with pytest.raises((RuntimeError, Error)):
                await verify_checkpoint_storage_ready(conn)
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(text("REVOKE SELECT ON langgraph_cp.checkpoint_writes FROM reconcileos_checkpoint"))
        try:
            async with await AsyncConnection.connect(cp_url) as conn:
                with pytest.raises(RuntimeError, match="Checkpoint storage"):
                    await verify_checkpoint_storage_ready(conn)
        finally:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(text("GRANT SELECT ON langgraph_cp.checkpoint_writes TO reconcileos_checkpoint"))
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(text("GRANT USAGE ON SCHEMA public TO reconcileos_checkpoint"))
        try:
            async with await AsyncConnection.connect(cp_url) as conn:
                with pytest.raises(RuntimeError):
                    await verify_checkpoint_role_privileges(conn)
        finally:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(text("REVOKE USAGE ON SCHEMA public FROM reconcileos_checkpoint"))
    finally:
        await cp_engine.dispose()
        await admin.dispose()


async def test_exhaustive_privilege_drift_and_business_readiness(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import get_settings
    from app.db.checkpoint import verify_checkpoint_role_privileges
    from app.db.engine import (
        get_engine,
        verify_app_role_privileges,
        verify_app_storage_ready,
    )
    from app.main import app

    for name, value in integration_urls.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("JWT_SECRET_KEY", "test-signing-key-32-bytes-minimum!!")
    monkeypatch.setenv("LEGACY_ERP_API_KEY", "test-erp-key")
    get_settings.cache_clear()
    get_engine.cache_clear()

    app_engine = create_async_engine(integration_urls["DATABASE_URL_APP"])
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    cp_url = integration_urls["DATABASE_URL_CHECKPOINT"]

    app_drift_cases = (
        (
            "GRANT TRUNCATE ON public.audit_events TO reconcileos_app",
            "REVOKE TRUNCATE ON public.audit_events FROM reconcileos_app",
        ),
        (
            "GRANT UPDATE (idempotency_key) ON public.audit_events TO reconcileos_app",
            "REVOKE UPDATE (idempotency_key) ON public.audit_events FROM reconcileos_app",
        ),
        (
            "GRANT SELECT (slug) ON public.tenants TO reconcileos_app",
            "REVOKE SELECT (slug) ON public.tenants FROM reconcileos_app",
        ),
        (
            "GRANT TRUNCATE ON public.exception_cases TO reconcileos_app",
            "REVOKE TRUNCATE ON public.exception_cases FROM reconcileos_app",
        ),
        (
            "GRANT DELETE ON public.idempotency_records TO reconcileos_app",
            "REVOKE DELETE ON public.idempotency_records FROM reconcileos_app",
        ),
        (
            "GRANT UPDATE ON SEQUENCE public.audit_events_seq_id_seq TO reconcileos_app",
            "REVOKE UPDATE ON SEQUENCE public.audit_events_seq_id_seq FROM reconcileos_app",
        ),
    )
    app_drift_cases += (
        ("GRANT UPDATE ON public.erp_intent_owners TO reconcileos_app",
         "REVOKE UPDATE ON public.erp_intent_owners FROM reconcileos_app"),
        ("GRANT UPDATE (case_id) ON public.erp_intent_owners TO reconcileos_app",
         "REVOKE UPDATE (case_id) ON public.erp_intent_owners FROM reconcileos_app"),
    )
    cp_drift_cases = (
        (
            "GRANT SELECT (id) ON public.exception_cases TO reconcileos_checkpoint",
            "REVOKE SELECT (id) ON public.exception_cases FROM reconcileos_checkpoint",
        ),
        (
            "GRANT USAGE ON SEQUENCE public.audit_events_seq_id_seq TO reconcileos_checkpoint",
            "REVOKE USAGE ON SEQUENCE public.audit_events_seq_id_seq FROM reconcileos_checkpoint",
        ),
        (
            "GRANT EXECUTE ON FUNCTION public.get_demo_tenants() TO reconcileos_checkpoint",
            "REVOKE EXECUTE ON FUNCTION public.get_demo_tenants() FROM reconcileos_checkpoint",
        ),
    )
    readiness_drift_cases = (
        (
            "ALTER TABLE public.idempotency_records ALTER COLUMN erp_writer_protocol SET DEFAULT 1",
            "ALTER TABLE public.idempotency_records ALTER COLUMN erp_writer_protocol DROP DEFAULT",
        ),
        (
            "ALTER TABLE public.idempotency_records DISABLE TRIGGER erp_intent_owner_required",
            "ALTER TABLE public.idempotency_records ENABLE TRIGGER erp_intent_owner_required",
        ),
        (
            "ALTER TABLE public.idempotency_records ENABLE REPLICA TRIGGER erp_intent_identity_immutable",
            "ALTER TABLE public.idempotency_records ENABLE TRIGGER erp_intent_identity_immutable",
        ),
        ("REVOKE INSERT ON public.erp_intent_owners FROM reconcileos_app",
         "GRANT INSERT ON public.erp_intent_owners TO reconcileos_app"),
        ("ALTER TABLE public.erp_intent_owners NO FORCE ROW LEVEL SECURITY",
         "ALTER TABLE public.erp_intent_owners FORCE ROW LEVEL SECURITY"),
        (
            "REVOKE UPDATE ON public.idempotency_records FROM reconcileos_app",
            "GRANT UPDATE ON public.idempotency_records TO reconcileos_app",
        ),
        (
            "REVOKE USAGE ON SEQUENCE public.audit_events_seq_id_seq FROM reconcileos_app",
            "GRANT USAGE ON SEQUENCE public.audit_events_seq_id_seq TO reconcileos_app",
        ),
    )

    try:
        for grant_sql, revoke_sql in app_drift_cases:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(text(grant_sql))
            try:
                with pytest.raises(RuntimeError):
                    await verify_app_role_privileges(app_engine)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://api"
                ) as client:
                    assert (await client.get("/readyz")).status_code == 503
            finally:
                async with admin.begin() as conn:
                    await conn.execute(text("SET ROLE reconcileos_owner"))
                    await conn.execute(text(revoke_sql))

        for grant_sql, revoke_sql in cp_drift_cases:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(text(grant_sql))
            try:
                async with await AsyncConnection.connect(cp_url) as conn:
                    with pytest.raises(RuntimeError):
                        await verify_checkpoint_role_privileges(conn)
            finally:
                async with admin.begin() as conn:
                    await conn.execute(text("SET ROLE reconcileos_owner"))
                    await conn.execute(text(revoke_sql))

        for revoke_sql, restore_sql in readiness_drift_cases:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(text(revoke_sql))
            try:
                with pytest.raises(RuntimeError):
                    await verify_app_storage_ready(app_engine)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://api"
                ) as client:
                    assert (await client.get("/readyz")).status_code == 503
            finally:
                async with admin.begin() as conn:
                    await conn.execute(text("SET ROLE reconcileos_owner"))
                    await conn.execute(text(restore_sql))

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api"
        ) as client:
            assert (await client.get("/readyz")).status_code == 200
    finally:
        await get_engine().dispose()
        get_engine.cache_clear()
        get_settings.cache_clear()
        await app_engine.dispose()
        await admin.dispose()


async def test_upgrade_from_0001_preserves_idempotency_and_readiness(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import get_settings
    from app.db.engine import get_engine
    from app.db.idempotency_store import (
        complete_idempotency_record,
        reserve_idempotency_key,
    )
    from app.domain.idempotency import compute_request_hash
    from app.main import app

    for name, value in integration_urls.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("JWT_SECRET_KEY", "test-signing-key-32-bytes-minimum!!")
    monkeypatch.setenv("LEGACY_ERP_API_KEY", "test-erp-key")
    get_settings.cache_clear()
    get_engine.cache_clear()

    backend_root = Path(__file__).resolve().parents[1]
    alembic_env = {
        **os.environ,
        "APP_ENV": "local",
        "DATABASE_URL_MIGRATOR": integration_urls["DATABASE_URL_MIGRATOR"],
    }
    tenant = uuid4()
    record_id = uuid4()
    payload = {"amount": "42.00"}
    req_hash = compute_request_hash(payload)

    def run_alembic(*args: str) -> None:
        subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=backend_root,
            env=alembic_env,
            check=True,
            capture_output=True,
            text=True,
        )

    try:
        run_alembic("downgrade", "0001_initial_schema_rls")

        admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
        try:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(
                    text("INSERT INTO public.tenants (id, slug, short_code, name) VALUES (:id, :slug, :slug, :slug)"),
                    {"id": tenant, "slug": str(tenant)},
                )
                await conn.execute(
                    text("""
                        INSERT INTO public.idempotency_records
                            (id, tenant_id, scope, idempotency_key, request_hash, outcome)
                        VALUES (:id, :tenant, 'erp', 'upgrade-key', :hash, 'FAILED')
                    """),
                    {"id": record_id, "tenant": tenant, "hash": req_hash},
                )
        finally:
            await admin.dispose()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api"
        ) as client:
            assert (await client.get("/readyz")).status_code == 503
        await get_engine().dispose()
        get_engine.cache_clear()

        run_alembic("upgrade", "head")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api"
        ) as client:
            ready = await client.get("/readyz")
            assert ready.status_code == 200 and ready.json() == {"status": "ready"}
        await get_engine().dispose()
        get_engine.cache_clear()

        app_engine = create_async_engine(integration_urls["DATABASE_URL_APP"])
        factory = async_sessionmaker(app_engine, expire_on_commit=False)
        try:
            async with tenant_session(tenant, session_factory=factory) as session:
                preserved = (await session.execute(
                    text("SELECT outcome, attempt_generation FROM public.idempotency_records WHERE id = :id"),
                    {"id": record_id},
                )).one()
                assert tuple(preserved) == ("FAILED", 1)

            retry = await reserve_idempotency_key(
                tenant, "erp", "upgrade-key", payload, session_factory=factory
            )
            assert retry["action"] == "RETRY_AFTER_FAILURE"
            assert retry["attempt_generation"] == 2
            with pytest.raises(RuntimeError, match="stale generation"):
                await complete_idempotency_record(
                    tenant, "erp", "upgrade-key", payload, "ACCEPTED",
                    attempt_generation=1, session_factory=factory,
                )
            done = await complete_idempotency_record(
                tenant, "erp", "upgrade-key", payload, "ACCEPTED",
                attempt_generation=2, erp_posting_id="post-upgraded", session_factory=factory,
            )
            assert done["outcome"] == "ACCEPTED" and done["attempt_generation"] == 2
        finally:
            await app_engine.dispose()
    finally:
        run_alembic("upgrade", "head")
        cleanup_admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
        try:
            async with cleanup_admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(
                    text("DELETE FROM public.idempotency_records WHERE tenant_id = :tenant"),
                    {"tenant": tenant},
                )
                await conn.execute(
                    text("DELETE FROM public.tenants WHERE id = :tenant"),
                    {"tenant": tenant},
                )
        finally:
            await cleanup_admin.dispose()
            await get_engine().dispose()
            get_engine.cache_clear()
            get_settings.cache_clear()


async def test_stale_checkpoint_schema_fails_readiness(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import get_settings
    from app.db.checkpoint import verify_checkpoint_storage_ready
    from app.db.engine import get_engine
    from app.main import app

    for name, value in integration_urls.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("JWT_SECRET_KEY", "test-signing-key-32-bytes-minimum!!")
    monkeypatch.setenv("LEGACY_ERP_API_KEY", "test-erp-key")
    get_settings.cache_clear()
    get_engine.cache_clear()

    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    cp_url = integration_urls["DATABASE_URL_CHECKPOINT"]
    try:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            max_v = (await conn.execute(
                text("SELECT max(v) FROM langgraph_cp.checkpoint_migrations")
            )).scalar_one()
            await conn.execute(
                text("DELETE FROM langgraph_cp.checkpoint_migrations WHERE v = :v"),
                {"v": max_v},
            )
        try:
            async with await AsyncConnection.connect(cp_url) as cp_conn:
                with pytest.raises(RuntimeError, match="Checkpoint schema migration"):
                    await verify_checkpoint_storage_ready(cp_conn)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://api"
            ) as client:
                assert (await client.get("/readyz")).status_code == 503
        finally:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(
                    text("INSERT INTO langgraph_cp.checkpoint_migrations (v) VALUES (:v) ON CONFLICT DO NOTHING"),
                    {"v": max_v},
                )

        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(
                text("ALTER TABLE langgraph_cp.checkpoint_writes RENAME COLUMN task_path TO task_path_stale")
            )
        try:
            async with await AsyncConnection.connect(cp_url) as cp_conn:
                with pytest.raises((Error, RuntimeError)):
                    await verify_checkpoint_storage_ready(cp_conn)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://api"
            ) as client:
                assert (await client.get("/readyz")).status_code == 503
        finally:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(
                    text("ALTER TABLE langgraph_cp.checkpoint_writes RENAME COLUMN task_path_stale TO task_path")
                )

        async with await AsyncConnection.connect(cp_url) as cp_conn:
            await verify_checkpoint_storage_ready(cp_conn)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api"
        ) as client:
            ready = await client.get("/readyz")
            assert ready.status_code == 200 and ready.json() == {"status": "ready"}
    finally:
        await get_engine().dispose()
        get_engine.cache_clear()
        get_settings.cache_clear()
        await admin.dispose()


async def test_upgrade_from_prior_branch_0001_preserves_higher_generation(
    integration_urls: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import get_settings
    from app.db.engine import get_engine
    from app.db.idempotency_store import (
        complete_idempotency_record,
        reserve_idempotency_key,
    )
    from app.domain.idempotency import compute_request_hash
    from app.main import app

    for name, value in integration_urls.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("JWT_SECRET_KEY", "test-signing-key-32-bytes-minimum!!")
    monkeypatch.setenv("LEGACY_ERP_API_KEY", "test-erp-key")
    get_settings.cache_clear()
    get_engine.cache_clear()

    backend_root = Path(__file__).resolve().parents[1]
    alembic_env = {
        **os.environ,
        "APP_ENV": "local",
        "DATABASE_URL_MIGRATOR": integration_urls["DATABASE_URL_MIGRATOR"],
    }
    tenant = uuid4()
    record_id = uuid4()
    payload = {"amount": "84.00"}
    req_hash = compute_request_hash(payload)

    def run_alembic(*args: str) -> None:
        subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=backend_root,
            env=alembic_env,
            check=True,
            capture_output=True,
            text=True,
        )

    try:
        run_alembic("downgrade", "0001_initial_schema_rls")

        admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
        try:
            async with admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(
                    text("ALTER TABLE public.idempotency_records ADD COLUMN attempt_generation INTEGER NOT NULL DEFAULT 1")
                )
                await conn.execute(
                    text("INSERT INTO public.tenants (id, slug, short_code, name) VALUES (:id, :slug, :slug, :slug)"),
                    {"id": tenant, "slug": str(tenant)},
                )
                await conn.execute(
                    text("""
                        INSERT INTO public.idempotency_records
                            (id, tenant_id, scope, idempotency_key, request_hash, outcome, attempt_generation)
                        VALUES (:id, :tenant, 'erp', 'prior-branch-key', :hash, 'FAILED', 4)
                    """),
                    {"id": record_id, "tenant": tenant, "hash": req_hash},
                )
        finally:
            await admin.dispose()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api"
        ) as client:
            assert (await client.get("/readyz")).status_code == 503
        await get_engine().dispose()
        get_engine.cache_clear()

        run_alembic("upgrade", "head")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api"
        ) as client:
            ready = await client.get("/readyz")
            assert ready.status_code == 200 and ready.json() == {"status": "ready"}
        await get_engine().dispose()
        get_engine.cache_clear()

        app_engine = create_async_engine(integration_urls["DATABASE_URL_APP"])
        factory = async_sessionmaker(app_engine, expire_on_commit=False)
        try:
            async with tenant_session(tenant, session_factory=factory) as session:
                preserved = (await session.execute(
                    text("SELECT outcome, attempt_generation FROM public.idempotency_records WHERE id = :id"),
                    {"id": record_id},
                )).one()
                assert tuple(preserved) == ("FAILED", 4)

            retry = await reserve_idempotency_key(
                tenant, "erp", "prior-branch-key", payload, session_factory=factory
            )
            assert retry["action"] == "RETRY_AFTER_FAILURE"
            assert retry["attempt_generation"] == 5
            with pytest.raises(RuntimeError, match="stale generation"):
                await complete_idempotency_record(
                    tenant, "erp", "prior-branch-key", payload, "ACCEPTED",
                    attempt_generation=4, session_factory=factory,
                )
            done = await complete_idempotency_record(
                tenant, "erp", "prior-branch-key", payload, "ACCEPTED",
                attempt_generation=5, erp_posting_id="post-prior-upgraded", session_factory=factory,
            )
            assert done["outcome"] == "ACCEPTED" and done["attempt_generation"] == 5
        finally:
            await app_engine.dispose()
    finally:
        run_alembic("upgrade", "head")
        cleanup_admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
        try:
            async with cleanup_admin.begin() as conn:
                await conn.execute(text("SET ROLE reconcileos_owner"))
                await conn.execute(
                    text("DELETE FROM public.idempotency_records WHERE tenant_id = :tenant"),
                    {"tenant": tenant},
                )
                await conn.execute(
                    text("DELETE FROM public.tenants WHERE id = :tenant"),
                    {"tenant": tenant},
                )
        finally:
            await cleanup_admin.dispose()
            await get_engine().dispose()
            get_engine.cache_clear()
            get_settings.cache_clear()
