"""Append-only, per-tenant audit chains."""

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import audit_events


def _json_safe(value: Any) -> Any:
    if isinstance(value, float):
        raise TypeError("Audit state must not contain floats")
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, (Decimal, UUID, date, datetime)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("Audit state keys must be strings")
        return {key: _json_safe(item) for key, item in value.items()}
    raise ValueError("Audit state contains an unsupported value")


def _row_dict(row: Any) -> dict[str, Any]:
    return {key: _json_safe(value) for key, value in dict(row).items()}


async def append_audit_event(
    session: AsyncSession,
    *,
    tenant_id: UUID | str,
    case_id: UUID | str | None,
    actor_sub: str,
    actor_role: str,
    action: str,
    reason: str,
    before_state: dict[str, Any] | None = None,
    after_state: dict[str, Any] | None = None,
    policy_version: int | None = None,
    checkpoint_ref: str | None = None,
    idempotency_key: str | None = None,
    erp_posting_id: str | None = None,
) -> dict[str, Any]:
    tid = UUID(str(tenant_id))
    case = UUID(str(case_id)) if case_id is not None else None
    before, after = _json_safe(before_state), _json_safe(after_state)
    if not session.in_transaction():
        raise ValueError("An active tenant transaction is required")
    configured = (
        await session.execute(
            text("SELECT current_setting('app.current_tenant_id', true)")
        )
    ).scalar_one()
    if configured != str(tid):
        raise ValueError("Audit tenant does not match the active tenant transaction")
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:tid, 0))"),
        {"tid": str(tid)},
    )
    prev_hash = (
        await session.execute(
            select(audit_events.c.event_hash)
            .where(audit_events.c.tenant_id == tid)
            .order_by(audit_events.c.seq_id.desc())
            .limit(1)
        )
    ).scalar_one_or_none() or "GENESIS"
    values = {
        "event_id": uuid4(),
        "tenant_id": tid,
        "case_id": case,
        "actor_sub": actor_sub,
        "actor_role": actor_role,
        "action": action,
        "reason": reason,
        "before_state": before,
        "after_state": after,
        "policy_version": policy_version,
        "checkpoint_ref": checkpoint_ref,
        "idempotency_key": idempotency_key,
        "erp_posting_id": erp_posting_id,
        "prev_hash": prev_hash,
    }
    canonical = json.dumps(
        _json_safe(values), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    values["event_hash"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    row = (
        (
            await session.execute(
                insert(audit_events).values(**values).returning(audit_events)
            )
        )
        .mappings()
        .one()
    )
    return _row_dict(row)


async def list_audit_events(
    session: AsyncSession,
    *,
    tenant_id: UUID | str,
    case_id: UUID | str | None = None,
) -> list[dict[str, Any]]:
    query = select(audit_events).where(audit_events.c.tenant_id == UUID(str(tenant_id)))
    if case_id is not None:
        query = query.where(audit_events.c.case_id == UUID(str(case_id)))
    rows = (await session.execute(query.order_by(audit_events.c.seq_id))).mappings()
    return [_row_dict(row) for row in rows]
