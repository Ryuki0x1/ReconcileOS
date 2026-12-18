"""Demo-only live scenario simulator endpoint."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header

from app.api.auth import _demo_enabled
from app.api.case_schemas import SimulatorRunRequest, SimulatorRunResponse
from app.auth.rbac import Principal, require_capability
from app.services.simulator_service import run_simulator_scenario

router = APIRouter(prefix="/simulator", tags=["simulator"])


@router.post(
    "/run",
    dependencies=[Depends(_demo_enabled)],
    response_model=SimulatorRunResponse,
)
async def run_scenario(
    body: SimulatorRunRequest,
    principal: Annotated[Principal, Depends(require_capability("run_simulator"))],
    x_idempotency_key: Annotated[str, Header(alias="X-Idempotency-Key", min_length=1)],
) -> dict[str, Any]:
    return await run_simulator_scenario(
        principal,
        idempotency_key=x_idempotency_key,
        scenario_id=body.scenario_id,
    )
