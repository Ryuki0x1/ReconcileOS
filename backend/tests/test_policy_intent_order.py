import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import idempotency_store
from app.db.idempotency_store import lock_active_case_fence, reserve_erp_intent
from app.db.session import tenant_session
from app.graph.nodes import post_erp_resolution
from app.graph.state import GraphDependencies
from app.services import policy_service
from app.services.case_service import _IdempotencyAdapter
from app.services.policy_service import update_tenant_policy

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_policy_writer_and_intent_boundary(integration_urls, monkeypatch):
    app = create_async_engine(
        integration_urls["DATABASE_URL_APP"], pool_size=2, max_overflow=0
    )
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    factory = async_sessionmaker(app, expire_on_commit=False)
    tid = uuid4()
    async with admin.begin() as conn:
        await conn.execute(text("SET ROLE reconcileos_owner"))
        await conn.execute(
            text(
                "INSERT INTO tenants (id, slug, short_code, name) VALUES (:t, :s, :s, :s)"
            ),
            {"t": tid, "s": str(tid)},
        )
        await conn.execute(
            text(
                "INSERT INTO tenant_policies (id, tenant_id, version, auto_approve_max_amount, auto_approve_max_pct, threshold_combination_mode, inclusive_bounds, dual_approval_threshold_amount, required_approvals_high_value, eligible_approver_roles, updated_by) VALUES (:id, :t, 1, 100, 2, 'AND', true, 1000, 2, ARRAY['finance_approver'], 'test')"
            ),
            {"id": uuid4(), "t": tid},
        )

    case_id = str(uuid4())
    decision_case_id = str(uuid4())
    async with tenant_session(tid, session_factory=factory) as session:
        for owner_id in (case_id, decision_case_id):
            await session.execute(
                text(
                    "INSERT INTO exception_cases "
                    " (id, tenant_id, external_invoice_id, vendor_name, currency, invoice_total, status, "
                    "policy_version, workflow_thread_id, injection_status, ledger_json, citations_json, llm_provider) "
                    "VALUES (:id, :tenant, :invoice, 'Synthetic', 'USD', 100, 'INGESTING', "
                    "1, :invoice, 'CLEAN', '{}'::jsonb, '[]'::jsonb, 'mock')"
                ),
                {"id": owner_id, "tenant": tid, "invoice": owner_id},
            )

    async def update_policy(expected):
        return await update_tenant_policy(
            tid,
            expected_version=expected,
            auto_approve_max_amount="10",
            auto_approve_max_pct="1",
            threshold_combination_mode="AND",
            inclusive_bounds=True,
            dual_approval_threshold_amount="50",
            required_approvals_high_value=2,
            eligible_approver_roles=["finance_approver"],
            actor_sub="admin",
            actor_role="tenant_admin",
            session_factory=factory,
        )

    class ERP:
        posts = 0

        async def post_resolution(self, invoice_id, key, payload):
            self.posts += 1
            # A separate connection must be able to update during remote I/O.
            if self.posts == 1:
                await asyncio.wait_for(update_policy(2), 3)
            return {"erp_posting_id": "synthetic"}

    erp = ERP()
    deps = GraphDependencies(
        erp=erp,
        retriever=None,
        llm=None,
        policy_loader=None,
        idempotency=_IdempotencyAdapter(factory, owner_case_id=case_id),
    )
    state = {
        "supplier_evidence_verified": True,
        "supplier_origin": "attested_signed",
        "tenant_id": str(tid),
        "case_id": case_id,
        "policy_version": 1,
        "invoice": {"invoice_id": "synthetic"},
        "match": {"invoice_total": "100", "currency": "USD"},
    }
    try:
        # First hold the policy lock inside intent reservation; writer must wait.
        entered, release = asyncio.Event(), asyncio.Event()
        original = idempotency_store.reserve_idempotency_key_in_session

        async def blocked(*args, **kwargs):
            entered.set()
            await release.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(
            idempotency_store, "reserve_idempotency_key_in_session", blocked
        )
        task = asyncio.create_task(
            reserve_erp_intent(
                tid,
                "erp_resolution",
                "ordered",
                {"amount": "1"},
                expected_policy_version=1,
                owner_case_id=case_id,
                session_factory=factory,
            )
        )
        await asyncio.wait_for(entered.wait(), 3)
        writer = asyncio.create_task(update_policy(1))
        try:
            await asyncio.wait_for(asyncio.shield(writer), 0.2)
            pytest.fail("policy writer committed while reservation held its lock")
        except TimeoutError:
            pass
        release.set()
        assert (await asyncio.wait_for(task, 3))["action"] == "PROCEED_NEW"
        assert (await asyncio.wait_for(writer, 3))["version"] == 2
        monkeypatch.setattr(
            idempotency_store, "reserve_idempotency_key_in_session", original
        )
        # Both auto and human decisions using the old version are rejected before intent or HTTP.
        for decision in (None, {"decision": "APPROVE_POST"}):
            result = await post_erp_resolution(
                {**state, "case_id": str(uuid4()), "human_decision": decision}, deps
            )
            assert result["pause_reason"] == "POLICY_CHANGED"
        assert erp.posts == 0
        async with app.connect() as conn:
            await conn.execute(
                text("select set_config('app.current_tenant_id', :tid, true)"),
                {"tid": str(tid)},
            )
            assert (
                await conn.execute(
                    text(
                        "select count(*) from idempotency_records where scope = 'erp_resolution'"
                    )
                )
            ).scalar_one() == 1
        result = await post_erp_resolution(
            {**state, "policy_version": 2}, deps
        )
        assert result["status"] == "AUTO_APPROVED" and erp.posts == 1
        decision_deps = GraphDependencies(
            erp=erp, retriever=None, llm=None, policy_loader=None,
            idempotency=_IdempotencyAdapter(factory, owner_case_id=decision_case_id),
        )
        result = await post_erp_resolution(
            {
                **state,
                "policy_version": 3,
                "case_id": decision_case_id,
                "human_decision": {"decision": "APPROVE_POST"},
            },
            decision_deps,
        )
        assert result["status"] == "APPROVED_POSTED" and erp.posts == 2
        # Writer acquires the lock first: reservation waits, then rejects the old version.
        updated, commit = asyncio.Event(), asyncio.Event()
        append = policy_service.append_audit_event

        async def hold_writer(*args, **kwargs):
            event = await append(*args, **kwargs)
            updated.set()
            await commit.wait()
            return event

        monkeypatch.setattr(policy_service, "append_audit_event", hold_writer)
        writer = asyncio.create_task(update_policy(3))
        await asyncio.wait_for(updated.wait(), 3)
        stale = asyncio.create_task(
            post_erp_resolution(
                {**state, "policy_version": 3, "case_id": str(uuid4())}, deps
            )
        )
        try:
            await asyncio.wait_for(asyncio.shield(stale), 0.2)
            pytest.fail("reservation passed an uncommitted policy update")
        except TimeoutError:
            pass
        commit.set()
        assert (await asyncio.wait_for(writer, 3))["version"] == 4
        assert (await asyncio.wait_for(stale, 3))["pause_reason"] == "POLICY_CHANGED"
        assert erp.posts == 2
    finally:
        await app.dispose()
        await admin.dispose()


async def test_decision_intent_requires_current_fence(integration_urls):
    app = create_async_engine(integration_urls["DATABASE_URL_APP"])
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    factory = async_sessionmaker(app, expire_on_commit=False)
    tid, case_id = uuid4(), str(uuid4())
    try:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(
                text("INSERT INTO tenants (id, slug, short_code, name) VALUES (:t, :s, :s, :s)"),
                {"t": tid, "s": str(tid)},
            )
            await conn.execute(
                text("INSERT INTO tenant_policies (id, tenant_id, version, auto_approve_max_amount, auto_approve_max_pct, threshold_combination_mode, inclusive_bounds, dual_approval_threshold_amount, required_approvals_high_value, eligible_approver_roles, updated_by) VALUES (:id, :t, 1, 100, 2, 'AND', true, 1000, 2, ARRAY['finance_approver'], 'test')"),
                {"id": uuid4(), "t": tid},
            )
            await conn.execute(
                text("INSERT INTO idempotency_records (id, tenant_id, scope, idempotency_key, request_hash, outcome, attempt_generation) VALUES (:id, :t, 'case_fence', :key, 'synthetic', 'IN_FLIGHT', 2)"),
                {"id": uuid4(), "t": tid, "key": case_id},
            )
        async with tenant_session(tid, session_factory=factory) as session:
            await session.execute(
                text(
                    "INSERT INTO exception_cases "
                    " (id, tenant_id, external_invoice_id, vendor_name, currency, invoice_total, status, "
                    "policy_version, workflow_thread_id, injection_status, ledger_json, citations_json, llm_provider) "
                    "VALUES (:id, :tenant, :invoice, 'Synthetic', 'USD', 100, 'INGESTING', "
                    "1, :invoice, 'CLEAN', '{}'::jsonb, '[]'::jsonb, 'mock')"
                ),
                {"id": case_id, "tenant": tid, "invoice": case_id},
            )
        kwargs = {"expected_policy_version": 1, "session_factory": factory, "owner_case_id": case_id}
        async with tenant_session(tid, session_factory=factory) as session:
            assert not await lock_active_case_fence(session, tid, case_id, 1)
            assert await lock_active_case_fence(session, tid, case_id, 2)
        stale = await reserve_erp_intent(tid, "erp_resolution", "erp-key", {}, case_fence=(case_id, 1), **kwargs)
        assert stale["action"] == "CASE_FENCE_LOST"
        async with app.connect() as conn:
            await conn.execute(text("select set_config('app.current_tenant_id', :tid, true)"), {"tid": str(tid)})
            assert (await conn.execute(text("select count(*) from idempotency_records where scope = 'erp_resolution'"))).scalar_one() == 0
        current = await reserve_erp_intent(tid, "erp_resolution", "erp-key", {}, case_fence=(case_id, 2), **kwargs)
        assert current["action"] == "PROCEED_NEW"
        approval_payload = {"decision": "APPROVE_POST"}
        approval_key = f"case:{case_id}"
        approval_intent = await reserve_erp_intent(
            tid, "erp_resolution", approval_key, approval_payload, case_fence=(case_id, 2), **kwargs,
        )
        assert not await idempotency_store.authorize_erp_dispatch(
            tid, "erp_resolution", approval_key, approval_payload,
            attempt_generation=approval_intent["attempt_generation"], case_fence=(case_id, 2),
            approval=idempotency_store.ApprovalDispatch("missing", "synthetic", 1, 1, "thread"),
            session_factory=factory,
        )
        async with tenant_session(tid, session_factory=factory) as session:
            marker = (await session.execute(text(
                "SELECT response_json FROM idempotency_records "
                "WHERE scope = 'erp_resolution' AND idempotency_key = :key"
            ), {"key": approval_key})).scalar_one()
            assert marker is None
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            await conn.execute(
                text("INSERT INTO idempotency_records (id, tenant_id, scope, idempotency_key, request_hash, outcome, attempt_generation) VALUES (:id, :t, 'webhook_invoice', 'delivery', 'synthetic', 'IN_FLIGHT', 2)"),
                {"id": uuid4(), "t": tid},
            )
        stale = await reserve_erp_intent(tid, "erp_resolution", "intake-erp", {}, intake_fence=("delivery", 1), **kwargs)
        assert stale["action"] == "INTAKE_FENCE_LOST"
        async with tenant_session(tid, session_factory=factory) as session:
            assert (await session.execute(text("select count(*) from idempotency_records where scope = 'erp_resolution' and idempotency_key = 'intake-erp'"))).scalar_one() == 0
        current = await reserve_erp_intent(tid, "erp_resolution", "intake-erp", {}, intake_fence=("delivery", 2), **kwargs)
        assert current["action"] == "PROCEED_NEW"
        dispatch = idempotency_store.authorize_erp_dispatch
        bound = {"attempt_generation": current["attempt_generation"], "session_factory": factory}
        assert not await dispatch(tid, "erp_resolution", "intake-erp", {}, intake_fence=("delivery", 1), **bound)
        assert not await dispatch(
            tid, "erp_resolution", "intake-erp", {"decision": "APPROVE_POST"},
            intake_fence=("delivery", 2), **bound,
        )
        assert await dispatch(tid, "erp_resolution", "intake-erp", {}, intake_fence=("delivery", 2), **bound)
        assert not await dispatch(tid, "erp_resolution", "intake-erp", {}, intake_fence=("delivery", 2), **bound)
        await idempotency_store.complete_idempotency_record(tid, "erp_resolution", "intake-erp", {}, "FAILED", **bound)
        retry = await reserve_erp_intent(
            tid, "erp_resolution", "intake-erp", {}, intake_fence=("delivery", 2), **kwargs,
        )
        assert retry["action"] == "ERP_INTENT_UNCERTAIN"
        assert retry["attempt_generation"] == bound["attempt_generation"]
    finally:
        await app.dispose()
        await admin.dispose()
