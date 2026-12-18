"""Tenant-scoped policy reads and audited updates."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.api.errors import DomainError
from app.api.schemas import PolicyUpdate
from app.auth.rbac import Principal, get_current_principal, require_capability
from app.services.policy_service import (
    PolicyValidationError,
    PolicyVersionConflictError,
    get_tenant_policy,
    update_tenant_policy,
)

router = APIRouter(prefix="/policy", tags=["policy"])


@router.get("")
async def read_policy(
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> dict[str, Any]:
    return await get_tenant_policy(principal.tenant_id)


@router.put("")
async def put_policy(
    body: PolicyUpdate,
    principal: Annotated[Principal, Depends(require_capability("edit_tenant_policy"))],
) -> dict[str, Any]:
    try:
        return await update_tenant_policy(
            principal.tenant_id,
            **body.model_dump(),
            actor_sub=principal.sub,
            actor_role=principal.role.value,
        )
    except PolicyVersionConflictError as exc:
        raise DomainError(
            409,
            "POLICY_VERSION_CONFLICT",
            "Policy version conflict",
            {"current_version": exc.current_version, "policy": exc.policy},
        ) from exc
    except PolicyValidationError as exc:
        raise DomainError(422, "INVALID_POLICY", str(exc)) from exc
