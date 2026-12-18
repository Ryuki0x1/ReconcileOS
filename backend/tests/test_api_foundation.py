"""HTTP boundary tests that do not require PostgreSQL or network access."""

from uuid import UUID

import httpx
import pytest

from app.api import auth, evals, policy
from app.auth.rbac import Principal, Role, get_current_principal
from app.config import get_settings
from app.main import app
from app.services.case_service import (
    _case_pause_reason,
    _clean_capabilities,
    _project_timeline,
    _workflow_outcome_error,
)

TENANT_ID = UUID("d7f2d86b-6460-46c7-995f-a69b334d35fd")
TENANT = {
    "id": TENANT_ID,
    "slug": "acme-industrial",
    "short_code": "ACME",
    "name": "Acme",
}


def test_case_capabilities_honor_disabled_demo_mode(demo_settings, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")
    get_settings.cache_clear()
    for status in (None, "HITL_PAUSED"):
        capabilities, locks = _clean_capabilities(
            Role.FINANCE_APPROVER, case_status=status, injection_status="CLEAN"
        )
        assert capabilities["run_simulator"] is False
        assert capabilities["run_evals"] is False
        assert locks["run_simulator"] == "Demo mode is disabled"


@pytest.mark.parametrize("pause_reason", ["SUPPLIER_MISMATCH", "PRICE_VARIANCE"])
def test_unverified_supplier_disables_financial_capabilities(demo_settings, pause_reason):
    capabilities, locks = _clean_capabilities(
        Role.FINANCE_APPROVER, case_status="HITL_PAUSED", injection_status="CLEAN",
        pause_reason=pause_reason, supplier_evidence_verified=False,
    )
    assert capabilities["escalate"]
    for action in ("approve_post", "short_pay", "request_credit_memo"):
        assert not capabilities[action]
        assert locks[action] == "Supplier identity requires reconciliation"


@pytest.mark.parametrize(
    ("reason", "verified", "mismatch", "origin", "expected"),
    [
        ("SUPPLIER_MISMATCH", True, False, None, "SUPPLIER_IDENTITY_UNVERIFIED"),
        ("SUPPLIER_MISMATCH", True, False, "bearer", "SUPPLIER_IDENTITY_UNVERIFIED"),
        ("SUPPLIER_MISMATCH", False, True, "signed", "SUPPLIER_MISMATCH"),
        ("SUPPLIER_MISMATCH", True, None, None, "SUPPLIER_MISMATCH"),
        ("MISSING_EVIDENCE", True, False, None, "MISSING_EVIDENCE"),
    ],
)
def test_historical_supplier_pause_reason(reason, verified, mismatch, origin, expected):
    ledger = {"supplier_evidence_verified": verified}
    if mismatch is not None:
        ledger["supplier_mismatch"] = mismatch
    if origin is not None:
        ledger["supplier_origin"] = origin
    assert _case_pause_reason({"pause_reason": reason, "ledger_json": ledger}) == expected


@pytest.mark.parametrize("reason", ["UNKNOWN_OUTCOME", "RECONCILE_UNKNOWN"])
def test_workflow_unknown_outcomes_are_consistent(reason):
    error = _workflow_outcome_error(
        reason, idempotency_key="request", erp_key="case:123", case_id=TENANT_ID,
        policy_version=1, checkpoint_version=1, status="HITL_PAUSED",
    )
    assert error is not None
    assert (error.status_code, error.error_code) == (504, "ERP_OUTCOME_UNKNOWN")


def test_timeline_only_shows_actual_interrupt():
    arguments = {"provider": "mock", "thread_id": "thread", "status": "HITL_PAUSED",
                 "pause_reason": "REVIEW", "policy_version": 1}
    assert _project_timeline([], **arguments) == []
    assert _project_timeline([], **arguments, pending_interrupt=True)[0]["state"] == "paused"


def test_timeline_reports_receipt_payload_mismatch_without_payload():
    timeline = _project_timeline(
        [{"event": "ERP_UNKNOWN_OUTCOME", "reason": "ERP_RECEIPT_PAYLOAD_MISMATCH"}],
        provider="mock", thread_id="thread", status="HITL_PAUSED",
        pause_reason="UNKNOWN_OUTCOME", policy_version=1,
    )
    assert timeline[0]["reason"] == "ERP receipt payload did not match the authorized resolution"


@pytest.fixture
def demo_settings(monkeypatch):
    monkeypatch.setenv("DATABASE_URL_APP", "postgresql+psycopg://localhost/test")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-key-that-is-at-least-32-bytes-long")
    monkeypatch.setenv("LEGACY_ERP_API_KEY", "test-key")
    monkeypatch.setenv("DEMO_MODE", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_cors_exposes_correlation_id_header() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        allowed = await client.get(
            "/healthz", headers={"Origin": "http://localhost:5173"}
        )
        assert allowed.status_code == 200
        assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert allowed.headers["x-correlation-id"]
        exposed = {
            header.strip().lower()
            for header in allowed.headers.get(
                "access-control-expose-headers", ""
            ).split(",")
        }
        assert "x-correlation-id" in exposed

        not_found = await client.get(
            "/api/v1/does-not-exist", headers={"Origin": "http://127.0.0.1:5173"}
        )
        assert not_found.status_code == 404
        assert (
            not_found.headers["access-control-allow-origin"]
            == "http://127.0.0.1:5173"
        )
        assert not_found.headers["x-correlation-id"]
        exposed_404 = {
            header.strip().lower()
            for header in not_found.headers.get(
                "access-control-expose-headers", ""
            ).split(",")
        }
        assert "x-correlation-id" in exposed_404

        disallowed = await client.get(
            "/healthz", headers={"Origin": "https://evil.example"}
        )
        assert disallowed.status_code == 200
        assert "access-control-allow-origin" not in disallowed.headers


@pytest.mark.asyncio
async def test_cors_and_correlation_on_unhandled_500(demo_settings, monkeypatch):
    async def boom():
        raise RuntimeError("secret_db_marker_9911")

    monkeypatch.setattr(auth, "get_demo_tenants", boom)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        for origin in ("http://localhost:5173", "http://127.0.0.1:5173"):
            for supplied in (None, "cid-unhandled-test-1"):
                headers = {"Origin": origin}
                if supplied is not None:
                    headers["X-Correlation-ID"] = supplied
                response = await client.get(
                    "/api/v1/auth/demo-directory", headers=headers
                )
                assert response.status_code == 500
                assert response.headers["access-control-allow-origin"] == origin
                exposed = {
                    header.strip().lower()
                    for header in response.headers.get(
                        "access-control-expose-headers", ""
                    ).split(",")
                }
                assert "x-correlation-id" in exposed
                correlation_id = response.headers["x-correlation-id"]
                assert correlation_id
                if supplied is not None:
                    assert correlation_id == supplied
                assert response.json() == {
                    "error_code": "HTTP_500",
                    "message": "Internal server error",
                    "detail": None,
                    "correlation_id": correlation_id,
                }
                assert "secret_db_marker_9911" not in response.text

        disallowed = await client.get(
            "/api/v1/auth/demo-directory",
            headers={"Origin": "https://evil.example"},
        )
        assert disallowed.status_code == 500
        assert "access-control-allow-origin" not in disallowed.headers
        disallowed_cid = disallowed.headers["x-correlation-id"]
        assert disallowed_cid
        assert disallowed.json() == {
            "error_code": "HTTP_500",
            "message": "Internal server error",
            "detail": None,
            "correlation_id": disallowed_cid,
        }
        assert "secret_db_marker_9911" not in disallowed.text


@pytest.mark.asyncio
async def test_demo_auth_and_disabled_mode(demo_settings, monkeypatch):
    async def tenants():
        return [TENANT, {**TENANT, "slug": "other"}]

    monkeypatch.setattr(auth, "get_demo_tenants", tenants)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        directory = await client.get("/api/v1/auth/demo-directory")
        assert directory.status_code == 200
        assert len(directory.json()["tenants"]) == 1
        token = await client.post(
            "/api/v1/auth/demo-token",
            json={
                "tenant_slug": "acme-industrial",
                "role": "finance_approver",
                "actor_suffix": "alice",
            },
        )
        assert token.status_code == 200
        payload = token.json()
        assert payload["capabilities"]["approve_post"] is True
        me = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {payload['access_token']}"},
        )
        assert me.status_code == 200
        assert me.json()["actor"] == {
            "sub": "demo:finance_approver:alice",
            "role": "finance_approver",
        }
        monkeypatch.setenv("DEMO_MODE", "false")
        get_settings.cache_clear()
        assert (await client.get("/api/v1/auth/demo-directory")).status_code == 404
        assert (
            await client.post(
                "/api/v1/auth/demo-token",
                json={"tenant_slug": "acme-industrial", "role": "analyst"},
            )
        ).status_code == 404
        assert (
            await client.post("/api/v1/auth/demo-token", json={})
        ).status_code == 404


@pytest.mark.asyncio
async def test_policy_authorization_validation_and_correlation(
    demo_settings, monkeypatch
):
    async def tenants():
        return [TENANT]

    async def update(tenant_id, **kwargs):
        assert tenant_id == TENANT_ID
        assert kwargs["actor_role"] == Role.TENANT_ADMIN.value
        return {
            "version": 2,
            "auto_approve_max_amount": kwargs["auto_approve_max_amount"],
        }

    monkeypatch.setattr(auth, "get_demo_tenants", tenants)
    monkeypatch.setattr(policy, "update_tenant_policy", update)
    body = {
        "expected_version": 1,
        "auto_approve_max_amount": "100",
        "auto_approve_max_pct": "2",
        "threshold_combination_mode": "AND",
        "inclusive_bounds": True,
        "dual_approval_threshold_amount": "10000",
        "required_approvals_high_value": 2,
        "eligible_approver_roles": ["finance_approver"],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def token(role):
            result = await client.post(
                "/api/v1/auth/demo-token",
                json={"tenant_slug": "acme-industrial", "role": role},
            )
            return {"Authorization": f"Bearer {result.json()['access_token']}"}

        denied = await client.put(
            "/api/v1/policy", json=body, headers=await token("analyst")
        )
        assert denied.status_code == 403
        admin = await token("tenant_admin")
        updated = await client.put("/api/v1/policy", json=body, headers=admin)
        assert updated.status_code == 200 and updated.json()["version"] == 2
        bad = await client.put(
            "/api/v1/policy",
            json={**body, "auto_approve_max_amount": 1.5},
            headers={**admin, "X-Correlation-ID": "test-request"},
        )
        assert bad.status_code == 422
        assert (
            bad.json()["correlation_id"]
            == bad.headers["X-Correlation-ID"]
            == "test-request"
        )
        assert bad.json()["error_code"] == "VALIDATION_ERROR"
        for change in (
            {"required_approvals_high_value": 1},
            {"inclusive_bounds": False},
            {"eligible_approver_roles": []},
            {"eligible_approver_roles": ["tenant_admin"]},
            {"eligible_approver_roles": ["finance_approver", "finance_approver"]},
        ):
            assert (
                await client.put(
                    "/api/v1/policy", json={**body, **change}, headers=admin
                )
            ).status_code == 422


@pytest.mark.asyncio
async def test_disabled_demo_routes_hide_malformed_json_and_keep_auditor_scorecard(
    demo_settings, monkeypatch
):
    monkeypatch.setenv("DEMO_MODE", "false")
    get_settings.cache_clear()
    app.dependency_overrides[get_current_principal] = lambda: Principal(
        "auditor", TENANT_ID, Role.AUDITOR, False
    )

    async def scorecard(tenant_id):
        return {
            "latest_golden_eval": None,
            "rls_verification": {"status": "NOT_VERIFIED"},
            "history": [],
        }

    monkeypatch.setattr(evals, "get_eval_scorecard", scorecard)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            for path in (
                "/api/v1/auth/demo-token",
                "/api/v1/simulator/run",
                "/api/v1/evals/run",
            ):
                result = await client.post(
                    path, content="{", headers={"Content-Type": "application/json"}
                )
                assert (
                    result.status_code == 404
                    and result.json()["error_code"] == "HTTP_404"
                )
                assert (
                    result.json()["correlation_id"]
                    == result.headers["X-Correlation-ID"]
                )
            assert (await client.get("/api/v1/evals/scorecard")).status_code == 200
    finally:
        app.dependency_overrides.clear()
