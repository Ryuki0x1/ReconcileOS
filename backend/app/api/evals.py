"""Authenticated evaluation scorecard endpoints."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from app.api.auth import _demo_enabled
from app.auth.rbac import Principal, require_capability
from app.services.eval_service import (
    EvalScorecard,
    get_eval_scorecard,
    run_and_persist_golden_eval,
)

router = APIRouter(prefix="/api/v1/evals", tags=["evals"])


@router.get("/scorecard", response_model=EvalScorecard)
async def scorecard(
    principal: Annotated[Principal, Depends(require_capability("read_scorecard"))],
) -> dict[str, Any]:
    return await get_eval_scorecard(principal.tenant_id)


@router.post(
    "/run", response_model=EvalScorecard, dependencies=[Depends(_demo_enabled)]
)
async def run(
    principal: Annotated[Principal, Depends(require_capability("run_evals"))],
) -> dict[str, Any]:
    return await run_and_persist_golden_eval(
        principal.tenant_id, actor_sub=principal.sub, actor_role=principal.role.value
    )
