"""Tenant-scoped reservation and guarded outcome transitions."""
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import idempotency_records as records
from app.db.session import tenant_session
from app.domain.idempotency import compute_request_hash, evaluate_idempotency_record


def _reject_floats(value: Any) -> None:
    if isinstance(value, float):
        raise TypeError("financial payloads must use decimal strings, not floats")
    if isinstance(value, dict):
        for item in value.values():
            _reject_floats(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_floats(item)


async def reserve_idempotency_key(
    tenant_id: UUID | str, scope: str, idempotency_key: str, payload: dict[str, Any],
    *, session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    if not scope or not idempotency_key:
        raise ValueError("scope and idempotency key are required")
    _reject_floats(payload)
    request_hash = compute_request_hash(payload)
    tid = UUID(str(tenant_id))
    async with tenant_session(tid, session_factory=session_factory) as session:
        result = await session.execute(
            insert(records).values(id=uuid4(), tenant_id=tid, scope=scope,
                idempotency_key=idempotency_key, request_hash=request_hash, outcome="IN_FLIGHT")
            .on_conflict_do_nothing(index_elements=[records.c.tenant_id, records.c.scope, records.c.idempotency_key])
            .returning(records)
        )
        row = result.mappings().first()
        if row is not None:
            return {"action": "PROCEED_NEW", "attempt_generation": row["attempt_generation"], "record": dict(row)}
        result = await session.execute(select(records).where(
            records.c.tenant_id == tid, records.c.scope == scope,
            records.c.idempotency_key == idempotency_key).with_for_update())
        existing = result.mappings().one()
        action = evaluate_idempotency_record(existing["outcome"], existing["request_hash"], request_hash)
        if action == "RETRY_AFTER_FAILURE":
            result = await session.execute(update(records).where(records.c.id == existing["id"])
                .values(outcome="IN_FLIGHT", attempt_generation=records.c.attempt_generation + 1, updated_at=func.now()).returning(records))
            existing = result.mappings().one()
        return {"action": action, "attempt_generation": existing["attempt_generation"], "record": dict(existing)}


async def _transition(
    tenant_id: UUID | str, scope: str, idempotency_key: str, payload: dict[str, Any],
    *, attempt_generation: int, expected: str, outcome: str, erp_posting_id: str | None,
    response: dict[str, Any] | None, session_factory: async_sessionmaker[AsyncSession] | None,
) -> dict[str, Any]:
    _reject_floats(payload)
    request_hash = compute_request_hash(payload)
    tid = UUID(str(tenant_id))
    async with tenant_session(tid, session_factory=session_factory) as session:
        result = await session.execute(update(records).where(
            records.c.tenant_id == tid, records.c.scope == scope,
            records.c.idempotency_key == idempotency_key, records.c.request_hash == request_hash,
            records.c.outcome == expected, records.c.attempt_generation == attempt_generation).values(outcome=outcome, erp_posting_id=erp_posting_id,
            response_json=response, updated_at=func.now()).returning(records))
        row = result.mappings().first()
        if row is None:
            raise RuntimeError("idempotency transition rejected: stale generation or invalid state")
        return dict(row)


async def complete_idempotency_record(
    tenant_id: UUID | str, scope: str, idempotency_key: str, payload: dict[str, Any],
    outcome: str, *, attempt_generation: int, erp_posting_id: str | None = None, response: dict[str, Any] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    if outcome not in {"ACCEPTED", "FAILED", "UNKNOWN"}:
        raise ValueError("invalid completion outcome")
    return await _transition(tenant_id, scope, idempotency_key, payload, attempt_generation=attempt_generation, expected="IN_FLIGHT",
        outcome=outcome, erp_posting_id=erp_posting_id, response=response, session_factory=session_factory)


async def reconcile_unknown_record(
    tenant_id: UUID | str, scope: str, idempotency_key: str, payload: dict[str, Any],
    outcome: str, *, attempt_generation: int, erp_posting_id: str | None = None, response: dict[str, Any] | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    if outcome not in {"ACCEPTED", "FAILED"}:
        raise ValueError("unknown outcome must reconcile to ACCEPTED or FAILED")
    return await _transition(tenant_id, scope, idempotency_key, payload, attempt_generation=attempt_generation, expected="UNKNOWN",
        outcome=outcome, erp_posting_id=erp_posting_id, response=response, session_factory=session_factory)
