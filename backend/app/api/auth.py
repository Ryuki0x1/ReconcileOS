"""Demo identity issuance and verified current identity."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from app.api.schemas import DemoTokenRequest
from app.auth.jwt import mint_token
from app.auth.rbac import Principal, Role, get_capabilities, get_current_principal
from app.config import get_settings
from app.db.session import get_demo_tenants

router = APIRouter(prefix="/auth", tags=["auth"])
_DEMO_SLUGS = {"acme-industrial", "northstar-medtech"}


def _demo_enabled() -> None:
    if not get_settings().demo_mode:
        raise HTTPException(status_code=404, detail="Not found")


def _capabilities(
    role: Role, demo_mode: bool | None = None
) -> tuple[dict[str, Any], dict[str, str]]:
    caps = get_capabilities(role, demo_mode=demo_mode)
    locks: dict[str, str] = caps.pop("lock_reasons")
    return caps, locks


@router.get("/demo-directory", dependencies=[Depends(_demo_enabled)])
async def demo_directory() -> dict[str, Any]:
    tenants = [
        tenant for tenant in await get_demo_tenants() if tenant["slug"] in _DEMO_SLUGS
    ]
    return {"tenants": tenants, "roles": [role.value for role in Role]}


@router.post("/demo-token", dependencies=[Depends(_demo_enabled)])
async def demo_token(body: DemoTokenRequest) -> dict[str, Any]:
    tenants = await get_demo_tenants()
    tenant = next((item for item in tenants if item["slug"] == body.tenant_slug), None)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Not found")
    settings = get_settings()
    now = datetime.now(UTC)
    subject = f"demo:{body.role.value}:{body.actor_suffix or 'default'}"
    token = mint_token(
        sub=subject,
        tenant_id=str(tenant["id"]),
        role=body.role.value,
        demo_session=True,
        settings=settings,
        now=now,
    )
    capabilities, locks = _capabilities(body.role, settings.demo_mode)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": (
            now + timedelta(minutes=settings.jwt_expire_minutes)
        ).isoformat(),
        "tenant": tenant,
        "actor": {"sub": subject, "role": body.role.value},
        "capabilities": capabilities,
        "lock_reasons": locks,
    }


@router.get("/me")
async def me(
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> dict[str, Any]:
    tenants = await get_demo_tenants()
    tenant = next(
        (item for item in tenants if str(item["id"]) == str(principal.tenant_id)), None
    )
    if tenant is None:
        raise HTTPException(status_code=404, detail="Not found")
    capabilities, locks = _capabilities(principal.role, get_settings().demo_mode)
    return {
        "actor": {"sub": principal.sub, "role": principal.role.value},
        "tenant": tenant,
        "capabilities": capabilities,
        "lock_reasons": locks,
    }
