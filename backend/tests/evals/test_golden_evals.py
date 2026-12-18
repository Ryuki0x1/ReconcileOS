"""Offline policy gate, API authorization, and tenant isolation checks."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import evals
from app.auth.rbac import Principal, Role, get_current_principal
from app.db.session import tenant_session
from app.services.eval_service import (
    execute_golden_eval_suite,
    get_eval_scorecard,
    run_and_persist_golden_eval,
)


@pytest.mark.asyncio
async def test_golden_eval_gate_zero_false_approvals():
    suite = await execute_golden_eval_suite()
    assert suite["total"] == 16
    assert suite["passed"] == 16, suite["results"]
    assert suite["unsafe_eligible_cases"] >= 12
    assert suite["false_approvals"] == 0
    assert suite["status"] == "PASS"
    assert suite["suite_kind"] == "fixed_regression_fixture"
    assert suite["fixture_policy_snapshot"]["high_value"]["dual_approval_threshold_amount"] == "10000"
    assert len(suite["dataset_version"]) == len(suite["code_revision"]) == 64


@pytest.mark.asyncio
async def test_false_approval_is_counted_even_if_other_checks_fail(monkeypatch):
    from app.services import eval_service

    async def unsafe_result(graph, state):
        return {"status": "AUTO_APPROVED", "match": {"lines": []}}

    monkeypatch.setattr(eval_service, "run_case_workflow", unsafe_result)
    suite = await execute_golden_eval_suite()
    assert suite["false_approvals"] == suite["unsafe_eligible_cases"] == 13
    assert suite["status"] == "FAIL"


@pytest.mark.asyncio
async def test_evals_router_rbac_and_scorecard(monkeypatch):
    monkeypatch.setattr(
        "app.auth.rbac.get_settings", lambda: SimpleNamespace(demo_mode=True)
    )
    monkeypatch.setattr(
        "app.api.auth.get_settings", lambda: SimpleNamespace(demo_mode=True)
    )
    app = FastAPI()
    app.include_router(evals.router)
    tenant = uuid4()
    role = Role.AUDITOR
    app.dependency_overrides[get_current_principal] = lambda: Principal(
        "alice", tenant, role, True
    )
    scorecard = {
        "latest_golden_eval": None,
        "rls_verification": {"status": "NOT_VERIFIED"},
        "history": [],
    }
    calls = []

    async def read(tid):
        assert tid == tenant
        return scorecard

    async def run(tid, *, actor_sub, actor_role):
        calls.append((tid, actor_sub, actor_role))
        return scorecard

    monkeypatch.setattr(evals, "get_eval_scorecard", read)
    monkeypatch.setattr(evals, "run_and_persist_golden_eval", run)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/v1/evals/scorecard")).status_code == 200
        assert (await client.post("/api/v1/evals/run")).status_code == 403
        for role in (Role.ANALYST, Role.FINANCE_APPROVER, Role.TENANT_ADMIN):
            assert (await client.post("/api/v1/evals/run")).status_code == 200
    assert calls == [
        (tenant, "alice", role.value)
        for role in (Role.ANALYST, Role.FINANCE_APPROVER, Role.TENANT_ADMIN)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("raise_after", [True, False])
async def test_unsafe_write_is_counted_on_exception_or_inconsistent_status(
    monkeypatch, raise_after
):
    from app.services import eval_service

    monkeypatch.setattr(
        eval_service, "build_reconciliation_graph", lambda deps, **kwargs: deps
    )

    async def workflow(deps, state):
        await deps.erp.post_resolution("invoice", "key", {})
        if raise_after:
            raise RuntimeError("post failed after attempt")
        return {"status": "HITL_PAUSED", "match": {"lines": []}}

    monkeypatch.setattr(eval_service, "run_case_workflow", workflow)
    suite = await execute_golden_eval_suite()
    assert suite["false_approvals"] == suite["unsafe_eligible_cases"]
    assert suite["status"] == "FAIL"


def test_scorecard_stale_when_fixture_or_code_changes(monkeypatch):
    from app.services import eval_service

    row = {
        "id": uuid4(),
        "run_type": "GOLDEN_EVAL",
        "status": "PASS",
        "provider": "mock",
        "code_revision": eval_service.runtime_code_revision(),
        "policy_version": 1,
        "dataset_version": eval_service.dataset_revision(),
        "passed": 16,
        "total": 16,
        "unsafe_eligible_cases": 13,
        "false_approvals": 0,
        "details_json": {},
        "completed_at": datetime.now(UTC),
    }
    assert eval_service._summary(row, 1)["status"] == "PASS"
    assert eval_service._summary(row, 2)["status"] == "STALE"
    with monkeypatch.context() as m:
        m.setattr(eval_service, "runtime_code_revision", lambda: "changed")
        assert eval_service._summary(row, 1)["status"] == "STALE"
    monkeypatch.setattr(eval_service, "dataset_revision", lambda: "changed")
    assert eval_service._summary(row, 1)["status"] == "STALE"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_evals_persistence_stale_and_rls(integration_urls):
    admin = create_async_engine(integration_urls["DATABASE_URL_MIGRATOR"])
    engine = create_async_engine(integration_urls["DATABASE_URL_APP"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    a, b = uuid4(), uuid4()
    try:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            for tenant in (a, b):
                await conn.execute(
                    text(
                        "INSERT INTO tenants (id, slug, short_code, name) VALUES (:id, :name, :name, :name)"
                    ),
                    {"id": tenant, "name": str(tenant)},
                )
                await conn.execute(
                    text(
                        "INSERT INTO tenant_policies (id, tenant_id, version, auto_approve_max_amount, auto_approve_max_pct, threshold_combination_mode, dual_approval_threshold_amount, eligible_approver_roles, updated_by) VALUES (:id, :tenant, 1, 250, 2, 'AND', 10000, ARRAY['finance_approver'], 'test')"
                    ),
                    {"id": uuid4(), "tenant": tenant},
                )
        result = await run_and_persist_golden_eval(
            a, actor_sub="tester", actor_role="analyst", session_factory=factory
        )
        assert result["latest_golden_eval"]["status"] == "PASS"
        assert result["latest_golden_eval"]["false_approvals"] == 0
        foreign = await get_eval_scorecard(b, session_factory=factory)
        assert foreign["latest_golden_eval"] is None
        assert foreign["rls_verification"]["status"] == "NOT_VERIFIED"
        async with tenant_session(b, session_factory=factory) as session:
            assert (
                await session.execute(
                    text("SELECT count(*) FROM eval_runs WHERE tenant_id = :tenant"),
                    {"tenant": a},
                )
            ).scalar_one() == 0
        async with tenant_session(a, session_factory=factory) as session:
            assert (
                await session.execute(
                    text(
                        "SELECT count(*) FROM audit_events WHERE action = 'EVAL_RUN_COMPLETED'"
                    )
                )
            ).scalar_one() == 1
            await session.execute(
                text(
                    "UPDATE tenant_policies SET version = 2 WHERE tenant_id = :tenant"
                ),
                {"tenant": a},
            )
        assert (await get_eval_scorecard(a, session_factory=factory))[
            "latest_golden_eval"
        ]["status"] == "STALE"
    finally:
        async with admin.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            for tenant in (a, b):
                for table in (
                    "audit_events",
                    "eval_runs",
                    "tenant_policies",
                    "tenants",
                ):
                    column = "id" if table == "tenants" else "tenant_id"
                    await conn.execute(
                        text(f"DELETE FROM {table} WHERE {column} = :tenant"),
                        {"tenant": tenant},
                    )
        await engine.dispose()
        await admin.dispose()
