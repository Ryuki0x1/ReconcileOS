"""Tenant-scoped reservation and guarded outcome transitions."""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, null, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import erp_intent_owners, exception_cases, tenant_policies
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


async def recorded_erp_history_blocks_correction(
    session: AsyncSession, tenant_id: UUID, case_id: UUID, external_invoice_id: str,
) -> bool:
    """Check recorded evidence only; absence is not proof correction is safe.

    The caller must hold the relevant admission locks and a tenant transaction.
    """
    if not session.in_transaction():
        raise ValueError("an active tenant transaction is required")
    owners = erp_intent_owners
    cases = exception_cases
    joined = records.outerjoin(owners, records.c.id == owners.c.intent_id).outerjoin(
        cases,
        (cases.c.id == owners.c.case_id)
        & (cases.c.tenant_id == owners.c.tenant_id)
        & (cases.c.external_invoice_id == owners.c.external_invoice_id),
    )
    blocked = select(records.c.id).select_from(joined).where(
        records.c.tenant_id == tenant_id,
        records.c.scope == "erp_resolution",
        or_(
            owners.c.intent_id.is_(None), owners.c.tenant_id != records.c.tenant_id,
            cases.c.id.is_(None), owners.c.case_id == case_id,
            owners.c.external_invoice_id == external_invoice_id,
        ),
    ).exists()
    selector, result = (await session.execute(select(
        func.current_setting("app.current_tenant_id", True), blocked,
    ))).one()
    if selector != str(tenant_id):
        raise ValueError("tenant transaction selector does not match")
    return bool(result)


async def lock_case_and_check_erp_history(
    session: AsyncSession, tenant_id: UUID, case_id: UUID,
) -> bool:
    """Lock the authoritative case until the caller commits, then check history.

    The caller owns the tenant-scoped transaction and must retain it through
    admission. A missing or invisible case raises rather than admitting it.
    """
    if not session.in_transaction():
        raise ValueError("an active tenant transaction is required")
    selector = (await session.execute(select(
        func.current_setting("app.current_tenant_id", True),
    ))).scalar_one()
    if selector != str(tenant_id):
        raise ValueError("tenant transaction selector does not match")
    invoice_id = (await session.execute(select(
        exception_cases.c.external_invoice_id,
    ).where(
        exception_cases.c.tenant_id == tenant_id, exception_cases.c.id == case_id,
    ).with_for_update())).scalar_one()
    return await recorded_erp_history_blocks_correction(session, tenant_id, case_id, invoice_id)


async def reserve_idempotency_key_in_session(
    session: AsyncSession,
    tenant_id: UUID | str,
    scope: str,
    idempotency_key: str,
    payload: dict[str, Any],
    *,
    stale_after_seconds: int | None = None,
    erp_intent: bool = False,
    historical_replay_hash: str | None = None,
    erp_owner: tuple[UUID, str] | None = None,
) -> dict[str, Any]:
    if not scope or not idempotency_key:
        raise ValueError("scope and idempotency key are required")
    _reject_floats(payload)
    request_hash = compute_request_hash(payload)
    tid = UUID(str(tenant_id))
    result = await session.execute(
        insert(records).values(id=uuid4(), tenant_id=tid, scope=scope,
            idempotency_key=idempotency_key, request_hash=request_hash, outcome="IN_FLIGHT",
            erp_writer_protocol=1 if erp_owner is not None else None)
        .on_conflict_do_nothing(index_elements=[records.c.tenant_id, records.c.scope, records.c.idempotency_key])
        .returning(records)
    )
    row = result.mappings().first()
    if row is not None:
        if erp_owner is not None:
            await session.execute(insert(erp_intent_owners).values(
                intent_id=row["id"], tenant_id=tid, case_id=erp_owner[0],
                external_invoice_id=erp_owner[1],
            ))
        return {"action": "PROCEED_NEW", "attempt_generation": row["attempt_generation"], "record": dict(row), "reclaimed_stale": False}
    result = await session.execute(select(records).where(
        records.c.tenant_id == tid, records.c.scope == scope,
        records.c.idempotency_key == idempotency_key).with_for_update())
    existing = result.mappings().one()
    if (historical_replay_hash is not None
            and existing["request_hash"] == historical_replay_hash
            and existing["outcome"] in ("ACCEPTED", "REPLAY_IGNORED")):
        return {"action": "REPLAY_RETURN_EXISTING", "attempt_generation": existing["attempt_generation"],
                "record": dict(existing), "reclaimed_stale": False}
    is_stale = False
    if stale_after_seconds is not None and existing["outcome"] == "IN_FLIGHT":
        db_now = (await session.execute(select(func.now()))).scalar_one()
        updated_at = existing["updated_at"]
        if isinstance(db_now, datetime) and isinstance(updated_at, datetime):
            if db_now.tzinfo is None:
                db_now = db_now.replace(tzinfo=UTC)
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=UTC)
            is_stale = (db_now - updated_at) >= timedelta(seconds=stale_after_seconds)
    action = evaluate_idempotency_record(
        existing["outcome"], existing["request_hash"], request_hash, is_stale_in_flight=is_stale
    )
    if erp_intent and action == "RETRY_AFTER_FAILURE":
        # Old FAILED rows do not establish whether an earlier POST reached ERP.
        return {"action": "ERP_INTENT_UNCERTAIN", "attempt_generation": existing["attempt_generation"],
                "record": dict(existing), "reclaimed_stale": False}
    if action == "RETRY_AFTER_FAILURE":
        result = await session.execute(update(records).where(records.c.id == existing["id"])
            .values(outcome="IN_FLIGHT", attempt_generation=records.c.attempt_generation + 1, updated_at=func.now()).returning(records))
        existing = result.mappings().one()
    return {"action": action, "attempt_generation": existing["attempt_generation"], "record": dict(existing), "reclaimed_stale": is_stale and action == "RETRY_AFTER_FAILURE"}


async def reserve_idempotency_key(
    tenant_id: UUID | str, scope: str, idempotency_key: str, payload: dict[str, Any],
    *, session_factory: async_sessionmaker[AsyncSession] | None = None,
    stale_after_seconds: int | None = None,
) -> dict[str, Any]:
    tid = UUID(str(tenant_id))
    async with tenant_session(tid, session_factory=session_factory) as session:
        return await reserve_idempotency_key_in_session(
            session, tid, scope, idempotency_key, payload, stale_after_seconds=stale_after_seconds
        )


async def find_accepted_erp_intent(
    tenant_id: UUID | str, key: str, payload: dict[str, Any],
    *, session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any] | None:
    """Observe a matching accepted receipt without acquiring or changing an intent."""
    tid = UUID(str(tenant_id))
    async with tenant_session(tid, session_factory=session_factory) as session:
        row = (await session.execute(select(records).where(
            records.c.tenant_id == tid, records.c.scope == "erp_resolution",
            records.c.idempotency_key == key,
            records.c.request_hash == compute_request_hash(payload),
            records.c.outcome == "ACCEPTED", records.c.erp_posting_id.is_not(None),
        ))).mappings().first()
        return dict(row) if row is not None else None


async def lock_active_case_fence(
    session: AsyncSession, tenant_id: UUID, case_id: str, generation: int
) -> bool:
    """Check ownership and prevent takeover until the caller's transaction ends."""
    return await _lock_active_owner(session, tenant_id, "case_fence", case_id, generation)


async def lock_active_intake_fence(
    session: AsyncSession, tenant_id: UUID, key: str, generation: int,
) -> bool:
    return await _lock_active_owner(session, tenant_id, "webhook_invoice", key, generation)


async def _lock_active_owner(
    session: AsyncSession, tenant_id: UUID, scope: str, key: str, generation: int
) -> bool:
    fence = (await session.execute(
        select(records.c.outcome, records.c.attempt_generation).where(
            records.c.tenant_id == tenant_id, records.c.scope == scope,
            records.c.idempotency_key == key,
        ).with_for_update()
    )).first()
    return fence is not None and fence.outcome == "IN_FLIGHT" and fence.attempt_generation == generation


async def reserve_erp_intent(
    tenant_id: UUID | str, scope: str, idempotency_key: str, payload: dict[str, Any],
    *, expected_policy_version: int,
    case_fence: tuple[str, int] | None = None,
    intake_fence: tuple[str, int] | None = None,
    owner_case_id: str | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    """Order authorization and reservation against the policy writer's row lock."""
    tid = UUID(str(tenant_id))
    async with tenant_session(tid, session_factory=session_factory) as session:
        version = (await session.execute(
            select(tenant_policies.c.version)
            .where(tenant_policies.c.tenant_id == tid)
            .with_for_update(read=True)
        )).scalar_one()
        if case_fence is not None and not await lock_active_case_fence(session, tid, *case_fence):
            return {"action": "CASE_FENCE_LOST"}
        if intake_fence is not None and not await lock_active_intake_fence(session, tid, *intake_fence):
            return {"action": "INTAKE_FENCE_LOST"}
        if version != expected_policy_version:
            return {"action": "POLICY_CHANGED", "current_policy_version": version}
        owner = None
        if owner_case_id is not None:
            case_id = UUID(owner_case_id)
            invoice_id = (await session.execute(select(exception_cases.c.external_invoice_id).where(
                exception_cases.c.tenant_id == tid, exception_cases.c.id == case_id,
            ).with_for_update())).scalar_one()
            owner = (case_id, invoice_id)
        return await reserve_idempotency_key_in_session(
            session, tid, scope, idempotency_key, payload, erp_intent=True, erp_owner=owner,
        )


@dataclass(frozen=True)
class ApprovalDispatch:
    key: str
    request_hash: str
    generation: int
    case_version: int
    thread_id: str


async def authorize_erp_dispatch(
    tenant_id: UUID | str, scope: str, key: str, payload: dict[str, Any],
    *, attempt_generation: int,
    case_fence: tuple[str, int] | None = None,
    intake_fence: tuple[str, int] | None = None,
    approval: ApprovalDispatch | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> bool:
    """Grant dispatch once, while the workflow and the exact intent still match."""
    tid = UUID(str(tenant_id))
    request_hash = compute_request_hash(payload)
    async with tenant_session(tid, session_factory=session_factory) as session:
        if case_fence is not None and not await lock_active_case_fence(session, tid, *case_fence):
            return False
        if intake_fence is not None and not await lock_active_intake_fence(session, tid, *intake_fence):
            return False
        intent_match = (
            records.c.tenant_id == tid, records.c.scope == scope,
            records.c.idempotency_key == key, records.c.request_hash == request_hash,
            records.c.outcome == "IN_FLIGHT", records.c.attempt_generation == attempt_generation,
            records.c.response_json.is_(None),
        )
        decision_row_id = None
        if approval is not None:
            if case_fence is None or payload.get("decision") != "APPROVE_POST":
                return False
            case_id = UUID(case_fence[0])
            if scope != "erp_resolution" or key != f"case:{case_id}":
                return False
            decision_row_id = (await session.execute(select(records.c.id).where(
                records.c.tenant_id == tid, records.c.scope == f"decision:{case_id}",
                records.c.idempotency_key == approval.key,
                records.c.request_hash == approval.request_hash,
                records.c.outcome == "IN_FLIGHT", records.c.attempt_generation == approval.generation,
                or_(records.c.response_json.is_(None), func.jsonb_typeof(records.c.response_json) == "null"),
            ).with_for_update())).scalar_one_or_none()
            if decision_row_id is None:
                return False
            intent = (await session.execute(
                select(records.c.id).where(*intent_match).with_for_update()
            )).scalar_one_or_none()
            if intent is None:
                return False
            current_case = (await session.execute(select(exception_cases.c.id).where(
                exception_cases.c.tenant_id == tid, exception_cases.c.id == case_id,
                exception_cases.c.status == "HITL_PAUSED",
                exception_cases.c.checkpoint_version == approval.case_version,
                exception_cases.c.workflow_thread_id == approval.thread_id,
            ).with_for_update())).scalar_one_or_none()
            if current_case is None:
                return False
        claimed = await session.execute(
            update(records).where(*intent_match)
            .values(response_json={"dispatch_authorized": True}, updated_at=func.now())
            .returning(records.c.id)
        )
        if claimed.first() is None:
            return False
        if approval is not None and decision_row_id is not None:
            await session.execute(update(records).where(records.c.id == decision_row_id).values(
                response_json={"approval_dispatch": {
                    "erp_key": key, "erp_generation": attempt_generation, "erp_request_hash": request_hash,
                    "case_version": approval.case_version, "thread_id": approval.thread_id,
                }},
                updated_at=func.now(),
            ))
        return True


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
            response_json=null() if response is None else response,
            updated_at=func.now()).returning(records))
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
