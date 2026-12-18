"""Tenant-scoped reconciliation case queue, evidence detail, decisions, and audit."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from app.api.case_schemas import (
    CaseAuditResponse,
    CaseDecisionRequest,
    CaseDecisionResponse,
    CaseDetailResponse,
    CaseListResponse,
)
from app.auth.rbac import Principal, get_current_principal
from app.services.case_service import (
    get_case_audit,
    get_case_detail,
    list_cases,
    submit_case_decision,
)

router = APIRouter(prefix="/cases", tags=["cases"])


@router.get("", response_model=CaseListResponse)
async def read_cases(
    principal: Annotated[Principal, Depends(get_current_principal)],
    status: Annotated[list[str] | None, Query()] = None,
    min_variance: Annotated[str | None, Query()] = None,
    max_variance: Annotated[str | None, Query()] = None,
    currency: Annotated[str | None, Query()] = None,
    sla_filter: Annotated[str, Query()] = "all",
    injection_only: Annotated[bool, Query()] = False,
    sort: Annotated[str, Query()] = "sla_asc",
    page: Annotated[int, Query(ge=1, le=200)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict[str, Any]:
    return await list_cases(
        principal,
        statuses=status,
        min_variance=min_variance,
        max_variance=max_variance,
        currency=currency,
        sla_filter=sla_filter,
        injection_only=injection_only,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@router.get("/{case_id}", response_model=CaseDetailResponse)
async def read_case_detail(
    case_id: UUID,
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> dict[str, Any]:
    return await get_case_detail(principal, case_id)


@router.post("/{case_id}/decisions", response_model=CaseDecisionResponse)
async def post_case_decision(
    case_id: UUID,
    body: CaseDecisionRequest,
    principal: Annotated[Principal, Depends(get_current_principal)],
    x_idempotency_key: Annotated[str, Header(alias="X-Idempotency-Key", min_length=1)],
) -> dict[str, Any]:
    return await submit_case_decision(
        principal,
        case_id,
        idempotency_key=x_idempotency_key,
        request=body,
    )


@router.get("/{case_id}/audit", response_model=CaseAuditResponse)
async def read_case_audit(
    case_id: UUID,
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> dict[str, Any]:
    return await get_case_audit(principal, case_id)
