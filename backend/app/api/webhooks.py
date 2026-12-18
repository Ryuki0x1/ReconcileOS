"""Authenticated ERP invoice webhook ingestion endpoint."""

import hashlib
import hmac
import re
import time
from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError

from app.api.case_schemas import WebhookInvoiceRequest, WebhookInvoiceResponse
from app.api.errors import DomainError
from app.auth.rbac import Role, bearer, get_current_principal
from app.config import get_settings
from app.domain.supplier_origin import WebhookOrigin
from app.services.case_service import ingest_invoice_webhook, resolve_tenant_info

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@dataclass(frozen=True)
class WebhookAuthorization:
    tenant_id: UUID
    actor_sub: str
    actor_role: str
    origin: WebhookOrigin


async def _authorize_webhook(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
    x_erp_signature: str | None,
    x_tenant_id: str | None,
    x_idempotency_key: str | None,
    x_erp_timestamp: str | None,
) -> WebhookAuthorization:
    if credentials is not None:
        principal = get_current_principal(credentials)
        if principal.role == Role.AUDITOR:
            raise DomainError(
                403,
                "CAPABILITY_DENIED",
                "Read-only auditor cannot ingest ERP webhooks",
            )
        return WebhookAuthorization(
            principal.tenant_id, principal.sub, principal.role.value, WebhookOrigin.BEARER
        )

    if x_erp_signature is not None:
        if not x_tenant_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing X-Tenant-ID for signed ERP webhook",
            )
        try:
            tid = UUID(x_tenant_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid X-Tenant-ID",
            ) from exc
        settings = get_settings()
        secret = settings.webhook_tenant_secrets.get(str(tid))
        if (
            not secret
            or x_tenant_id != str(tid)
            or not x_erp_timestamp
            or not re.fullmatch(r"[0-9]{1,12}", x_erp_timestamp)
            or abs(time.time() - int(x_erp_timestamp)) > settings.webhook_replay_window_seconds
            or not x_idempotency_key
            or len(x_idempotency_key) > 128
            or not re.fullmatch(r"sha256=[0-9a-f]{64}", x_erp_signature)
            or not re.fullmatch(r"[!-~]+", x_idempotency_key)
        ):
            raise HTTPException(status_code=401, detail="Invalid ERP webhook signature")
        body = await request.body()
        canonical = "\n".join((request.method, request.url.path, str(tid),
                                  x_idempotency_key, x_erp_timestamp,
                                  hashlib.sha256(body).hexdigest()))
        expected = "sha256=" + hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(x_erp_signature, expected):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid ERP webhook signature",
            )
        await resolve_tenant_info(tid)
        origin = (
            WebhookOrigin.ATTESTED_SIGNED
            if str(tid) in settings.webhook_supplier_attesting_tenant_ids
            else WebhookOrigin.SIGNED
        )
        return WebhookAuthorization(tid, "erp:webhook", "system_erp", origin)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


@router.post("/erp/invoice", response_model=WebhookInvoiceResponse)
async def erp_invoice_webhook(
    request: Request,
    x_idempotency_key: Annotated[str | None, Header(alias="X-Idempotency-Key")] = None,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)] = None,
    x_erp_signature: Annotated[str | None, Header(alias="X-ERP-Signature")] = None,
    x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-ID")] = None,
    x_erp_timestamp: Annotated[str | None, Header(alias="X-ERP-Timestamp")] = None,
) -> dict[str, Any]:
    authorization = await _authorize_webhook(
        request, credentials, x_erp_signature, x_tenant_id, x_idempotency_key, x_erp_timestamp
    )
    if not x_idempotency_key:
        raise DomainError(422, "INVALID_IDEMPOTENCY_KEY", "Idempotency key is required")
    try:
        body = WebhookInvoiceRequest.model_validate_json(await request.body())
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    outcome = await ingest_invoice_webhook(
        authorization.tenant_id,
        actor_sub=authorization.actor_sub,
        actor_role=authorization.actor_role,
        origin=authorization.origin,
        idempotency_key=x_idempotency_key,
        request=body,
    )
    return outcome.response
