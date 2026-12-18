from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Annotated, Any
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.jwt import decode_token
from app.config import get_settings


class Role(str, Enum):
    ANALYST = "analyst"
    FINANCE_APPROVER = "finance_approver"
    TENANT_ADMIN = "tenant_admin"
    AUDITOR = "auditor"


@dataclass(frozen=True)
class Principal:
    sub: str
    tenant_id: UUID
    role: Role
    demo_session: bool


def get_capabilities(
    role: Role | str,
    *,
    case_status: str | None = None,
    injection_status: str | None = None,
    actor_sub: str | None = None,
    approvals_received: list[dict[str, Any]] | None = None,
    demo_mode: bool | None = None,
) -> dict[str, Any]:
    role = Role(role)
    financial = role == Role.FINANCE_APPROVER
    reason = "Requires role: finance_approver"
    if (
        financial
        and (case_status is not None or injection_status is not None)
        and case_status != "HITL_PAUSED"
    ):
        financial, reason = False, "Case is not awaiting a financial decision"
    if (
        financial
        and (case_status is not None or injection_status is not None)
        and injection_status != "CLEAN"
    ):
        financial, reason = False, "Untrusted text scan blocks financial decisions"
    if (
        financial
        and actor_sub
        and any(
            approval.get("actor_sub", approval.get("sub")) == actor_sub
            for approval in approvals_received or []
        )
    ):
        financial, reason = False, "DUPLICATE_APPROVER"
    caps: dict[str, Any] = {
        "read_evidence": True,
        "read_audit": True,
        "escalate": role != Role.AUDITOR,
        "approve_post": financial,
        "short_pay": financial,
        "request_credit_memo": financial,
        "edit_tenant_policy": role == Role.TENANT_ADMIN,
        "reveal_redacted_span": True,
        "run_simulator": role != Role.AUDITOR and demo_mode is not False,
        "run_evals": role != Role.AUDITOR and demo_mode is not False,
        "read_scorecard": True,
    }
    locks: dict[str, str] = {}
    for key in ("approve_post", "short_pay", "request_credit_memo"):
        if not caps[key]:
            locks[key] = reason
    if not caps["escalate"]:
        locks["escalate"] = "Read-only auditor cannot mutate"
    if not caps["edit_tenant_policy"]:
        locks["edit_tenant_policy"] = "Requires role: tenant_admin"
    for key in ("run_simulator", "run_evals"):
        if not caps[key]:
            locks[key] = (
                "Demo mode is disabled"
                if demo_mode is False
                else "Read-only auditor cannot mutate"
            )
    caps["lock_reasons"] = locks
    return caps


bearer = HTTPBearer(auto_error=False)


def get_current_principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        claims = decode_token(credentials.credentials)
        return Principal(
            sub=claims["sub"],
            tenant_id=UUID(claims["tenant_id"]),
            role=Role(claims["role"]),
            demo_session=claims["demo_session"],
        )
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def require_capability(capability: str) -> Callable[..., Principal]:
    def dependency(
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> Principal:
        capabilities = get_capabilities(
            principal.role, demo_mode=get_settings().demo_mode
        )
        if capabilities.get(capability) is not True:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Capability denied"
            )
        return principal

    return dependency
