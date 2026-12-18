from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest

from app.auth.jwt import decode_token, mint_token
from app.auth.rbac import Role, get_capabilities
from app.config import Settings


@pytest.mark.parametrize("role", list(Role))
def test_demo_capabilities_disabled(role):
    caps = get_capabilities(role, demo_mode=False)
    assert not caps["run_simulator"] and not caps["run_evals"]
    assert caps["read_scorecard"]


@pytest.mark.parametrize(
    "role,finance,edit,escalate,sim",
    [
        (Role.ANALYST, False, False, True, True),
        (Role.FINANCE_APPROVER, True, False, True, True),
        (Role.TENANT_ADMIN, False, True, True, True),
        (Role.AUDITOR, False, False, False, False),
    ],
)
def test_role_matrix(
    role: Role, finance: bool, edit: bool, escalate: bool, sim: bool
) -> None:
    caps = get_capabilities(role)
    assert caps["read_audit"] and caps["read_evidence"] and caps["reveal_redacted_span"]
    assert caps["approve_post"] is finance
    assert caps["short_pay"] is finance
    assert caps["request_credit_memo"] is finance
    assert caps["edit_tenant_policy"] is edit
    assert caps["escalate"] is escalate
    assert caps["run_simulator"] is sim
    if not finance:
        assert caps["lock_reasons"]["approve_post"]


@pytest.mark.parametrize(
    "status,scan",
    [
        ("POLICY_BLOCKED", "CLEAN"),
        ("HITL_PAUSED", "SCAN_UNAVAILABLE"),
        ("HITL_PAUSED", "QUARANTINED"),
    ],
)
def test_unsafe_case_denies_financial_actions(status: str, scan: str) -> None:
    caps = get_capabilities(
        Role.FINANCE_APPROVER, case_status=status, injection_status=scan
    )
    assert (
        not caps["approve_post"]
        and not caps["short_pay"]
        and not caps["request_credit_memo"]
    )
    assert caps["lock_reasons"]["approve_post"]


def test_duplicate_approver_cannot_decide() -> None:
    caps = get_capabilities(
        Role.FINANCE_APPROVER,
        case_status="HITL_PAUSED",
        injection_status="CLEAN",
        actor_sub="alice",
        approvals_received=[{"actor_sub": "alice"}],
    )
    assert caps["lock_reasons"]["approve_post"] == "DUPLICATE_APPROVER"
    assert not caps["approve_post"]


def test_jwt_valid_and_invalid(settings: Settings) -> None:
    token = mint_token(
        sub="alice",
        tenant_id=uuid4(),
        role="analyst",
        demo_session=True,
        settings=settings,
    )
    assert decode_token(token, settings=settings)["sub"] == "alice"
    header, payload, signature = token.split(".")
    changed = ("A" if signature[0] != "A" else "B") + signature[1:]
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(f"{header}.{payload}.{changed}", settings=settings)
    expired = mint_token(
        sub="alice",
        tenant_id=uuid4(),
        role="analyst",
        demo_session=True,
        settings=settings,
        now=datetime.now(UTC) - timedelta(days=1),
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(expired, settings=settings)
    other = settings.model_copy(update={"jwt_audience": "other"})
    with pytest.raises(jwt.InvalidAudienceError):
        decode_token(token, settings=other)
    unsigned = jwt.encode({"sub": "alice"}, key="", algorithm="none")
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(unsigned, settings=settings)
    wrong = jwt.encode({"sub": "alice"}, key="x" * 64, algorithm="HS384")
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(wrong, settings=settings)


def test_missing_case_scan_cannot_authorize_financial_decision() -> None:
    caps = get_capabilities(Role.FINANCE_APPROVER, case_status="HITL_PAUSED")
    assert not caps["approve_post"]
    assert caps["lock_reasons"]["approve_post"]
