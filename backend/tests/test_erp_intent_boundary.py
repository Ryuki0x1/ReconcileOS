import asyncio
import os
import subprocess
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.engine import verify_app_storage_ready
from app.db.idempotency_store import (
    complete_idempotency_record,
    lock_case_and_check_erp_history,
    recorded_erp_history_blocks_correction,
    reserve_erp_intent,
)
from app.db.session import tenant_session
from app.domain.idempotency import compute_request_hash

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_case_fence_serializes_reservation(integration_urls: dict[str, str]) -> None:
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    app = create_async_engine(integration_urls["DATABASE_URL_APP"])
    factory = async_sessionmaker(app, expire_on_commit=False)
    tenant, case = uuid4(), uuid4()
    values = {"tenant": tenant, "case": case, "invoice": str(case), "policy": uuid4()}
    try:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(text("INSERT INTO tenants (id, slug, short_code, name) VALUES (:tenant, :invoice, :invoice, :invoice)"), values)
            await conn.execute(text("INSERT INTO tenant_policies (id, tenant_id, version, auto_approve_max_amount, auto_approve_max_pct, threshold_combination_mode, dual_approval_threshold_amount, eligible_approver_roles, updated_by) VALUES (:policy, :tenant, 1, 1, 1, 'AND', 1, ARRAY['finance_approver'], 'test')"), values)
            await conn.execute(text("INSERT INTO exception_cases (id, tenant_id, external_invoice_id, vendor_name, currency, invoice_total, status, policy_version, workflow_thread_id, injection_status, ledger_json, citations_json, llm_provider) VALUES (:case, :tenant, :invoice, 'v', 'USD', 1, 'HITL_PAUSED', 1, :invoice, 'CLEAN', '{}'::jsonb, '[]'::jsonb, 'mock')"), values)
        async with tenant_session(tenant, session_factory=factory) as session:
            assert not await lock_case_and_check_erp_history(session, tenant, case)
            task = asyncio.create_task(reserve_erp_intent(
                tenant, "erp_resolution", "fence-test", {}, expected_policy_version=1,
                owner_case_id=str(case), session_factory=factory,
            ))
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=0.3)
                pytest.fail("reservation passed the held case lock")
            except TimeoutError:
                pass
        assert (await asyncio.wait_for(task, timeout=5))["action"] == "PROCEED_NEW"
        async with tenant_session(tenant, session_factory=factory) as session:
            assert await lock_case_and_check_erp_history(session, tenant, case)
    finally:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            for table in ("erp_intent_owners", "idempotency_records", "exception_cases", "tenant_policies"):
                await conn.execute(text(f"DELETE FROM public.{table} WHERE tenant_id = :tenant"), values)
            await conn.execute(text("DELETE FROM tenants WHERE id = :tenant"), values)
        await app.dispose()
        await admin.dispose()


async def test_erp_boundary_upgrade_and_replay(
    integration_urls: dict[str, str],
) -> None:
    env = {
        **os.environ,
        "DATABASE_URL_MIGRATOR": integration_urls["DATABASE_URL_MIGRATOR"],
    }
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    app = create_async_engine(integration_urls["DATABASE_URL_APP"])
    tenant, case, old, owned, unowned, other = (uuid4() for _ in range(6))
    factory = async_sessionmaker(app, expire_on_commit=False)
    values = {
        "tenant": tenant,
        "case": case,
        "old": old,
        "owned": owned,
        "unowned": unowned,
        "other": other,
        "invoice": str(case),
        "policy": uuid4(),
    }
    insert = text(
        "INSERT INTO public.idempotency_records (id, tenant_id, scope, idempotency_key, request_hash, outcome) VALUES (:id, :tenant, :scope, :key, 'hash', 'IN_FLIGHT')"
    )
    try:
        await asyncio.to_thread(
            subprocess.run,
            ["alembic", "downgrade", "0004_erp_intent_owners"],
            check=True,
            env=env,
        )
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, short_code, name) VALUES (:tenant, :invoice, :invoice, :invoice)"
                ),
                values,
            )
            await conn.execute(
                text(
                    "INSERT INTO public.exception_cases (id, tenant_id, external_invoice_id, vendor_name, currency, invoice_total, status, policy_version, workflow_thread_id, injection_status, ledger_json, citations_json, llm_provider) VALUES (:case, :tenant, :invoice, 'v', 'USD', 1, 'HITL_PAUSED', 1, :invoice, 'CLEAN', '{}'::jsonb, '[]'::jsonb, 'mock')"
                ),
                values,
            )
            await conn.execute(text("INSERT INTO tenant_policies (id, tenant_id, version, auto_approve_max_amount, auto_approve_max_pct, threshold_combination_mode, dual_approval_threshold_amount, eligible_approver_roles, updated_by) VALUES (:policy, :tenant, 1, 1, 1, 'AND', 1, ARRAY['finance_approver'], 'test')"), values)
            await conn.execute(text("INSERT INTO public.idempotency_records (id, tenant_id, scope, idempotency_key, request_hash, outcome, erp_posting_id) VALUES (:old, :tenant, 'erp_resolution', 'old', :hash, 'ACCEPTED', 'historical')"), {**values, "hash": compute_request_hash({})})
        await asyncio.to_thread(
            subprocess.run, ["alembic", "upgrade", "head"], check=True, env=env
        )
        async with app.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                {"tenant": str(tenant)},
            )
            async with AsyncSession(bind=conn) as session, session.begin():
                assert await recorded_erp_history_blocks_correction(
                    session, tenant, uuid4(), "unrelated"
                )
                with pytest.raises(ValueError, match="selector"):
                    await recorded_erp_history_blocks_correction(
                        session, uuid4(), case, str(case)
                    )
            await conn.execute(
                text(
                    "UPDATE public.idempotency_records SET outcome = 'ACCEPTED' WHERE id = :old"
                ),
                values,
            )
            result = await conn.execute(
                text(
                    "INSERT INTO public.idempotency_records (id, tenant_id, scope, idempotency_key, request_hash, outcome) VALUES (:other, :tenant, 'erp_resolution', 'old', 'hash', 'IN_FLIGHT') ON CONFLICT (tenant_id, scope, idempotency_key) DO NOTHING RETURNING id"
                ),
                values,
            )
            assert result.scalar_one_or_none() is None
        replay = await reserve_erp_intent(tenant, "erp_resolution", "old", {}, expected_policy_version=1, owner_case_id=str(case), session_factory=factory)
        assert replay["action"] == "REPLAY_RETURN_EXISTING"
        assert replay["record"]["erp_posting_id"] == "historical"
        current = await reserve_erp_intent(tenant, "erp_resolution", "current", {}, expected_policy_version=1, owner_case_id=str(case), session_factory=factory)
        assert current["action"] == "PROCEED_NEW"
        await complete_idempotency_record(tenant, "erp_resolution", "current", {}, "ACCEPTED", attempt_generation=current["attempt_generation"], session_factory=factory)
        with pytest.raises(DBAPIError) as rejected:
            async with app.begin() as conn:
                await conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(tenant)})
                await conn.execute(insert, {**values, "id": owned, "scope": "erp_resolution", "key": "owned"})
                await conn.execute(text("INSERT INTO public.erp_intent_owners (intent_id, tenant_id, case_id, external_invoice_id) VALUES (:owned, :tenant, :case, :invoice)"), values)
        assert rejected.value.orig.sqlstate == "23514"
        assert "current writer protocol" in str(rejected.value)
        with pytest.raises(DBAPIError):
            async with app.begin() as conn:
                await conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(tenant)})
                await conn.execute(text("UPDATE public.idempotency_records SET erp_writer_protocol = 1 WHERE id = :old"), values)
        with pytest.raises(DBAPIError):
            async with app.begin() as conn:
                await conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(tenant)})
                await conn.execute(text("UPDATE public.idempotency_records SET erp_writer_protocol = NULL WHERE id = :id"), {"id": current["record"]["id"]})
        with pytest.raises(DBAPIError):
            async with app.begin() as conn:
                await conn.execute(
                    text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                    {"tenant": str(tenant)},
                )
                await conn.execute(
                    insert,
                    {
                        **values,
                        "id": unowned,
                        "scope": "erp_resolution",
                        "key": "unowned",
                    },
                )
        async with app.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
                {"tenant": str(tenant)},
            )
            assert (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM public.idempotency_records WHERE id = :unowned"
                    ),
                    values,
                )
            ).scalar_one() == 0
            await conn.execute(
                insert, {**values, "id": other, "scope": "other", "key": "other"}
            )
        for row, scope in ((old, "other"), (other, "erp_resolution")):
            with pytest.raises(DBAPIError):
                async with app.begin() as conn:
                    await conn.execute(
                        text(
                            "SELECT set_config('app.current_tenant_id', :tenant, true)"
                        ),
                        {"tenant": str(tenant)},
                    )
                    await conn.execute(
                        text(
                            "UPDATE public.idempotency_records SET scope = :scope WHERE id = :id"
                        ),
                        {"scope": scope, "id": row},
                    )
        await asyncio.to_thread(
            subprocess.run, ["alembic", "downgrade", "0005_erp_intent_boundary"], check=True, env=env
        )
        with pytest.raises(RuntimeError, match="revision mismatch"):
            await verify_app_storage_ready(app)
        await asyncio.to_thread(subprocess.run, ["alembic", "upgrade", "head"], check=True, env=env)
        async with app.begin() as conn:
            await conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(tenant)})
            assert (await conn.execute(text("SELECT erp_writer_protocol FROM idempotency_records WHERE id = :id"), {"id": current["record"]["id"]})).scalar_one() is None
    finally:
        await asyncio.to_thread(
            subprocess.run, ["alembic", "upgrade", "head"], check=True, env=env
        )
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(
                text("DELETE FROM public.erp_intent_owners WHERE tenant_id = :tenant"),
                values,
            )
            await conn.execute(
                text(
                    "DELETE FROM public.idempotency_records WHERE tenant_id = :tenant"
                ),
                values,
            )
            await conn.execute(
                text("DELETE FROM public.exception_cases WHERE tenant_id = :tenant"),
                values,
            )
            await conn.execute(text("DELETE FROM public.tenant_policies WHERE tenant_id = :tenant"), values)
            await conn.execute(
                text("DELETE FROM public.tenants WHERE id = :tenant"), values
            )
        await app.dispose()
        await admin.dispose()


async def test_recorded_history_matching(integration_urls: dict[str, str]) -> None:
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    app = create_async_engine(integration_urls["DATABASE_URL_APP"])
    tenant, other_tenant, case, intent = (uuid4() for _ in range(4))
    values = {"tenant": tenant, "other": other_tenant, "case": case, "intent": intent,
              "invoice": str(case), "policy": uuid4()}
    try:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            for tid in (tenant, other_tenant):
                await conn.execute(text("INSERT INTO public.tenants (id, slug, short_code, name) VALUES (:id, :name, :name, :name)"), {"id": tid, "name": str(tid)})
            await conn.execute(text("INSERT INTO public.exception_cases (id, tenant_id, external_invoice_id, vendor_name, currency, invoice_total, status, policy_version, workflow_thread_id, injection_status, ledger_json, citations_json, llm_provider) VALUES (:case, :tenant, :invoice, 'v', 'USD', 1, 'HITL_PAUSED', 1, :invoice, 'CLEAN', '{}'::jsonb, '[]'::jsonb, 'mock')"), values)
            await conn.execute(text("INSERT INTO tenant_policies (id, tenant_id, version, auto_approve_max_amount, auto_approve_max_pct, threshold_combination_mode, dual_approval_threshold_amount, eligible_approver_roles, updated_by) VALUES (:policy, :tenant, 1, 1, 1, 'AND', 1, ARRAY['finance_approver'], 'test')"), values)
        async with app.begin() as conn:
            await conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(tenant)})
            async with AsyncSession(bind=conn) as session, session.begin():
                assert not await recorded_erp_history_blocks_correction(session, tenant, case, str(case))
                await conn.execute(text("INSERT INTO public.idempotency_records (id, tenant_id, scope, idempotency_key, request_hash, outcome) VALUES (:intent, :tenant, 'other', 'custom', 'hash', 'FAILED')"), values)
                assert not await recorded_erp_history_blocks_correction(session, tenant, case, str(case))
        result = await reserve_erp_intent(tenant, "erp_resolution", "custom-key", {}, expected_policy_version=1, owner_case_id=str(case), session_factory=async_sessionmaker(app, expire_on_commit=False))
        assert result["action"] == "PROCEED_NEW"
        async with app.begin() as conn:
            await conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(tenant)})
            async with AsyncSession(bind=conn) as session, session.begin():
                assert not await recorded_erp_history_blocks_correction(session, tenant, uuid4(), "unrelated")
                assert await recorded_erp_history_blocks_correction(session, tenant, case, "unrelated")
                assert await recorded_erp_history_blocks_correction(session, tenant, uuid4(), str(case))
        async with app.begin() as conn:
            await conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(other_tenant)})
            async with AsyncSession(bind=conn) as session, session.begin():
                assert not await recorded_erp_history_blocks_correction(session, other_tenant, case, str(case))
        async with AsyncSession(app) as session:
            with pytest.raises(ValueError, match="transaction"):
                await recorded_erp_history_blocks_correction(session, tenant, case, str(case))
    finally:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            for table in ("erp_intent_owners", "idempotency_records", "exception_cases", "tenant_policies"):
                await conn.execute(text(f"DELETE FROM public.{table} WHERE tenant_id = :tenant"), values)
            await conn.execute(text("DELETE FROM public.tenants WHERE id IN (:tenant, :other)"), values)
        await app.dispose()
        await admin.dispose()


async def test_upgrade_waits_for_old_writer(integration_urls: dict[str, str]) -> None:
    env = {**os.environ, "DATABASE_URL_MIGRATOR": integration_urls["DATABASE_URL_MIGRATOR"]}
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    app = create_async_engine(integration_urls["DATABASE_URL_APP"])
    tenant, case, intent = uuid4(), uuid4(), uuid4()
    values = {"tenant": tenant, "case": case, "intent": intent, "invoice": str(case)}
    process = None
    try:
        await asyncio.to_thread(subprocess.run, ["alembic", "downgrade", "0005_erp_intent_boundary"], check=True, env=env)
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(text("INSERT INTO tenants (id, slug, short_code, name) VALUES (:tenant, :invoice, :invoice, :invoice)"), values)
            await conn.execute(text("INSERT INTO exception_cases (id, tenant_id, external_invoice_id, vendor_name, currency, invoice_total, status, policy_version, workflow_thread_id, injection_status, ledger_json, citations_json, llm_provider) VALUES (:case, :tenant, :invoice, 'v', 'USD', 1, 'HITL_PAUSED', 1, :invoice, 'CLEAN', '{}'::jsonb, '[]'::jsonb, 'mock')"), values)
        async with app.begin() as conn:
            await conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(tenant)})
            await conn.execute(text("INSERT INTO idempotency_records (id, tenant_id, scope, idempotency_key, request_hash, outcome) VALUES (:intent, :tenant, 'erp_resolution', 'in-flight', 'hash', 'IN_FLIGHT')"), values)
            await conn.execute(text("INSERT INTO erp_intent_owners (intent_id, tenant_id, case_id, external_invoice_id) VALUES (:intent, :tenant, :case, :invoice)"), values)
            process = await asyncio.create_subprocess_exec("alembic", "upgrade", "head", env=env)
            async def wait_for_migration_lock() -> None:
                while True:
                    async with admin.connect() as observer:
                        waiting = (await observer.execute(text("""
                            SELECT EXISTS (SELECT 1 FROM pg_locks
                                WHERE relation = 'public.idempotency_records'::regclass
                                AND mode = 'AccessExclusiveLock' AND NOT granted)
                        """))).scalar_one()
                    if waiting:
                        return
                    if process is not None and process.returncode is not None:
                        pytest.fail("migration exited before waiting for the writer")
                    await asyncio.sleep(0.05)
            await asyncio.wait_for(wait_for_migration_lock(), timeout=10)
        assert await asyncio.wait_for(process.wait(), timeout=10) == 0
        async with app.begin() as conn:
            await conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(tenant)})
            assert (await conn.execute(text("SELECT erp_writer_protocol FROM idempotency_records WHERE id = :intent"), values)).scalar_one() is None
    finally:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        await asyncio.to_thread(subprocess.run, ["alembic", "upgrade", "head"], check=True, env=env)
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            for table in ("erp_intent_owners", "idempotency_records", "exception_cases"):
                await conn.execute(text(f"DELETE FROM public.{table} WHERE tenant_id = :tenant"), values)
            await conn.execute(text("DELETE FROM tenants WHERE id = :tenant"), values)
        await app.dispose()
        await admin.dispose()
