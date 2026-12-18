"""Narrow evidence checks and guarded admission for precision corrections."""

import logging
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, null, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.idempotency_store import (
    lock_active_intake_fence,
    lock_case_and_check_erp_history,
)
from app.db.models import (
    audit_events,
    exception_cases,
    idempotency_records,
    protocol_installation,
)
from app.domain.supplier_origin import WebhookOrigin
from app.services.audit_service import append_audit_event

PRE_ADMISSION_BUSY_MARKER = "CHECKPOINT_WRITER_BUSY"


def pre_admission_busy_response(case_id: UUID) -> dict[str, str]:
    return {"pre_admission_retry": PRE_ADMISSION_BUSY_MARKER, "case_id": str(case_id)}


class CorrectionFenceLostError(Exception):
    """Raised when the fresh intake fence is lost during correction admission."""


async def original_rejection_caller_matches(
    session: AsyncSession, *, tenant_id: UUID, case_id: UUID, link: dict[str, Any],
    actor_sub: str, actor_role: str, origin: WebhookOrigin,
) -> bool:
    """Match a bearer caller to one unambiguous rejection and immutable receipt.

    This is one evidence predicate, not correction admission. The caller must
    hold the saver lock and active intake lock before this receipt lock, then
    acquire the case fence and revalidate all evidence before committing. The
    audit event is a cooperating server assertion, not an independent credential.
    Signed and internal origins are deliberately outside this first predicate.
    """
    if not session.in_transaction():
        raise ValueError("an active tenant transaction is required")
    selector = (await session.execute(select(
        func.current_setting("app.current_tenant_id", True),
    ))).scalar_one()
    if selector != str(tenant_id):
        raise ValueError("tenant transaction selector does not match")
    if (origin is not WebhookOrigin.BEARER or not actor_sub
            or actor_role not in {"analyst", "finance_approver", "tenant_admin"}):
        return False
    key = link.get("idempotency_key")
    checkpoint_id = link.get("checkpoint_id")
    request_hash = link.get("request_hash")
    if (not isinstance(key, str) or not key
            or not isinstance(checkpoint_id, str) or not checkpoint_id
            or not isinstance(request_hash, str) or not request_hash
            or type(link.get("version")) is not int or link.get("version") != 1
            or link.get("tenant_id") != str(tenant_id)
            or link.get("case_id") != str(case_id) or link.get("supplier_origin") != origin.value
            or link.get("checkpoint_ns") != "" or type(link.get("generation")) is not int
            or link.get("generation") != 1 or type(link.get("case_version")) is not int
            or link.get("case_version") != 1):
        return False
    receipt = (await session.execute(select(idempotency_records).where(
        idempotency_records.c.tenant_id == tenant_id,
        idempotency_records.c.scope == "webhook_invoice",
        idempotency_records.c.idempotency_key == key,
    ).with_for_update())).mappings().first()
    if (receipt is None or receipt["outcome"] != "ACCEPTED"
            or receipt["attempt_generation"] != 1 or receipt["request_hash"] != request_hash
            or receipt["erp_posting_id"] is not None
            or receipt["response_json"] != {
                "deterministic_rejection": "FINANCIAL_PRECISION_EXCEEDED",
                "case_id": str(case_id), "rejection_source": "erp_match_precision_v1",
                "supplier_origin": origin.value, "checkpoint_link": link,
            }):
        return False
    stored_link = receipt["response_json"]["checkpoint_link"]
    if any(type(stored_link.get(field)) is not int for field in ("version", "generation", "case_version")):
        return False
    events = (await session.execute(select(audit_events).where(
        audit_events.c.tenant_id == tenant_id, audit_events.c.case_id == case_id,
        audit_events.c.action == "INTAKE_VALIDATION_REJECTED",
    ).limit(2))).mappings().all()
    if len(events) != 1:
        return False
    event = events[0]
    return bool(
        event["idempotency_key"] == key and event["checkpoint_ref"] == checkpoint_id
        and event["actor_sub"] == actor_sub and event["actor_role"] == actor_role
        and event["reason"] == "FINANCIAL_PRECISION_EXCEEDED"
        and event["before_state"] == {"status": "INGESTING"}
        and event["after_state"] == {"status": "POLICY_BLOCKED"}
        and event["erp_posting_id"] is None
    )


async def validate_precision_rejection_checkpoint(
    graph: Any,
    saver: Any,
    thread_id: str,
    link: dict[str, Any],
    *,
    tenant_id: UUID,
    case_id: UUID,
    external_invoice_id: str,
    origin: WebhookOrigin,
) -> bool:
    """Validate the terminal precision-rejection checkpoint while holding the saver lock."""
    try:
        if not isinstance(link, dict):
            return False
        idempotency_key = link.get("idempotency_key")
        checkpoint_id = link.get("checkpoint_id")
        request_hash = link.get("request_hash")
        if (
            type(link.get("version")) is not int or link.get("version") != 1
            or type(link.get("generation")) is not int or link.get("generation") != 1
            or type(link.get("case_version")) is not int or link.get("case_version") != 1
            or not isinstance(idempotency_key, str) or not idempotency_key
            or not isinstance(checkpoint_id, str) or not checkpoint_id
            or not isinstance(request_hash, str) or not request_hash
            or link.get("thread_id") != thread_id
            or link.get("checkpoint_ns") != ""
            or link.get("tenant_id") != str(tenant_id)
            or link.get("case_id") != str(case_id)
            or link.get("invoice_id") != external_invoice_id
            or link.get("supplier_origin") != origin.value
        ):
            return False
        root = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        latest = await saver.aget_tuple(root)
        if (
            latest is None
            or latest.pending_writes
            or latest.config.get("configurable", {}).get("thread_id") != thread_id
            or latest.config.get("configurable", {}).get("checkpoint_ns", "") != ""
            or latest.checkpoint.get("id") != checkpoint_id
            or latest.config.get("configurable", {}).get("checkpoint_id") != checkpoint_id
        ):
            return False
        pinned = {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": "",
                "checkpoint_id": checkpoint_id,
            }
        }
        exact = await saver.aget_tuple(pinned)
        snapshot = await graph.aget_state(pinned)
        newest = await saver.aget_tuple(root)
        if (
            exact is None
            or newest is None
            or exact.checkpoint.get("id") != checkpoint_id
            or newest.checkpoint.get("id") != checkpoint_id
            or exact.pending_writes
            or newest.pending_writes
        ):
            return False
        snapshot_config = snapshot.config.get("configurable", {})
        if (
            snapshot_config.get("thread_id") != thread_id
            or snapshot_config.get("checkpoint_ns", "") != ""
            or snapshot_config.get("checkpoint_id") != checkpoint_id
            or snapshot.next
            or snapshot.interrupts
            or snapshot.tasks
        ):
            return False
        state = snapshot.values
        if not isinstance(state, dict):
            return False
        invoice = state.get("invoice")
        expected_attempt = {
            "version": 1,
            "tenant_id": str(tenant_id),
            "case_id": str(case_id),
            "invoice_id": external_invoice_id,
            "request_hash": request_hash,
            "supplier_origin": origin.value,
            "idempotency_key": idempotency_key,
            "generation": 1,
            "case_version": 1,
        }
        state_attempt = state.get("intake_attempt")
        return not (
            state.get("tenant_id") != str(tenant_id)
            or state.get("case_id") != str(case_id)
            or not isinstance(invoice, dict)
            or invoice.get("invoice_id") != external_invoice_id
            or state.get("supplier_origin") != origin.value
            or type(state.get("checkpoint_version")) is not int
            or state.get("checkpoint_version") != 1
            or not isinstance(state_attempt, dict)
            or state_attempt != expected_attempt
            or type(state_attempt.get("version")) is not int
            or type(state_attempt.get("generation")) is not int
            or type(state_attempt.get("case_version")) is not int
            or state.get("rejection_outcome") != "erp_match_precision_v1"
            or state.get("status") != "INTAKE_REJECTED"
            or state.get("pause_reason") != "FINANCIAL_PRECISION_EXCEEDED"
            or type(state.get("required_approvals")) is not int
            or state.get("required_approvals") != 0
            or state.get("approvals_received") != []
            or state.get("human_decision") is not None
            or state.get("erp_posting_id") is not None
        )
    except Exception:  # noqa: BLE001 -- checkpoint evidence failures fail closed
        logging.getLogger(__name__).warning("Precision correction checkpoint validation unavailable")
        return False


async def admit_precision_correction_in_session(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    case_id: UUID,
    thread_id: str,
    external_invoice_id: str,
    idempotency_key: str,
    generation: int,
    actor_sub: str,
    actor_role: str,
    origin: WebhookOrigin,
    link: dict[str, Any],
    vendor_name: str,
    po_number: str | None,
    currency: str,
    invoice_total: Decimal,
    policy_version: int,
    synthetic_demo_data: bool,
    llm_provider: str,
) -> bool:
    """Atomically admit one fresh-key precision correction under existing locks."""
    if not session.in_transaction():
        raise ValueError("an active tenant transaction is required")
    selector = (await session.execute(select(
        func.current_setting("app.current_tenant_id", True),
    ))).scalar_one()
    if selector != str(tenant_id):
        raise ValueError("tenant transaction selector does not match")
    if origin is not WebhookOrigin.BEARER or type(generation) is not int or generation < 1:
        return False
    if not isinstance(link, dict):
        return False
    orig_key = link.get("idempotency_key")
    if not isinstance(orig_key, str) or not orig_key or orig_key == idempotency_key:
        return False
    # Lock order: fresh intake row (idempotency_records), original receipt, case/history.
    if not await lock_active_intake_fence(session, tenant_id, idempotency_key, generation):
        raise CorrectionFenceLostError
    if generation > 1:
        pending_response = (await session.execute(select(
            idempotency_records.c.response_json,
        ).where(
            idempotency_records.c.tenant_id == tenant_id,
            idempotency_records.c.scope == "webhook_invoice",
            idempotency_records.c.idempotency_key == idempotency_key,
            idempotency_records.c.attempt_generation == generation,
            idempotency_records.c.outcome == "IN_FLIGHT",
        ))).scalar_one_or_none()
        if pending_response != pre_admission_busy_response(case_id):
            return False
    if not await original_rejection_caller_matches(
        session, tenant_id=tenant_id, case_id=case_id, link=link,
        actor_sub=actor_sub, actor_role=actor_role, origin=origin,
    ):
        return False
    if await lock_case_and_check_erp_history(session, tenant_id, case_id):
        return False
    # Epoch read happens strictly after the idempotency_records access above.
    epoch = (await session.execute(
        select(protocol_installation.c.epoch)
    )).scalar_one_or_none()
    if epoch is None:
        return False
    current = (await session.execute(select(exception_cases).where(
        exception_cases.c.tenant_id == tenant_id,
        exception_cases.c.id == case_id,
    ))).mappings().first()
    if (
        current is None
        or current["external_invoice_id"] != external_invoice_id
        or current["workflow_thread_id"] != thread_id
        or current["status"] != "POLICY_BLOCKED"
        or current["pause_reason"] != "FINANCIAL_PRECISION_EXCEEDED"
        or type(current["checkpoint_version"]) is not int
        or current["checkpoint_version"] != 1
        or current["approvals_json"] != []
    ):
        return False
    ledger = dict(current["ledger_json"] or {})
    if ledger.get("erp_posting_id") is not None:
        return False
    owner = ledger.get("intake_owner")
    if (
        not isinstance(owner, dict)
        or type(owner.get("attempt_generation")) is not int
        or owner != {"idempotency_key": orig_key, "attempt_generation": 1}
    ):
        return False
    expected_birth = {
        "version": 1,
        "epoch": str(epoch),
        "tenant_id": str(tenant_id),
        "case_id": str(case_id),
        "invoice_id": external_invoice_id,
        "idempotency_key": orig_key,
        "generation": 1,
    }
    birth = ledger.get("intake_birth")
    if (
        not isinstance(birth, dict)
        or type(birth.get("version")) is not int
        or type(birth.get("generation")) is not int
        or birth != expected_birth
    ):
        return False
    checkpoint_id = link["checkpoint_id"]
    expected_proof = {"version": 1, "epoch": str(epoch), "checkpoint_link": link}
    proof = ledger.get("precision_rejection_evidence")
    if (
        not isinstance(proof, dict)
        or type(proof.get("version")) is not int
        or proof != expected_proof
    ):
        return False
    proof_link = proof.get("checkpoint_link")
    if (
        not isinstance(proof_link, dict)
        or type(proof_link.get("version")) is not int
        or type(proof_link.get("generation")) is not int
        or type(proof_link.get("case_version")) is not int
    ):
        return False
    events = (await session.execute(select(audit_events).where(
        audit_events.c.tenant_id == tenant_id,
        audit_events.c.case_id == case_id,
        audit_events.c.action == "INTAKE_VALIDATION_REJECTED",
    ).limit(2))).mappings().all()
    if len(events) != 1:
        return False
    event = events[0]
    if not (
        event["idempotency_key"] == orig_key
        and event["checkpoint_ref"] == checkpoint_id
        and event["actor_sub"] == actor_sub
        and event["actor_role"] == actor_role
        and event["reason"] == "FINANCIAL_PRECISION_EXCEEDED"
        and event["before_state"] == {"status": "INGESTING"}
        and event["after_state"] == {"status": "POLICY_BLOCKED"}
        and event["erp_posting_id"] is None
    ):
        return False
    updated = await session.execute(
        update(exception_cases).where(
            exception_cases.c.tenant_id == tenant_id,
            exception_cases.c.id == case_id,
            exception_cases.c.external_invoice_id == external_invoice_id,
            exception_cases.c.workflow_thread_id == thread_id,
            exception_cases.c.status == "POLICY_BLOCKED",
            exception_cases.c.pause_reason == "FINANCIAL_PRECISION_EXCEEDED",
            exception_cases.c.checkpoint_version == 1,
        ).values(
            vendor_name=vendor_name,
            po_number=po_number,
            currency=currency,
            invoice_total=invoice_total,
            matched_payable_total=None,
            variance_amount=None,
            variance_pct=None,
            status="INGESTING",
            pause_reason=None,
            policy_version=policy_version,
            checkpoint_version=2,
            injection_status="CLEAN",
            detector_reason=None,
            required_approvals=1,
            approvals_json=[],
            ledger_json={
                "intake_owner": {
                    "idempotency_key": idempotency_key,
                    "attempt_generation": generation,
                },
                "intake_birth": birth,
            },
            citations_json=[],
            email_json=None,
            timeline_json=[],
            sla_deadline_at=None,
            synthetic_demo_data=synthetic_demo_data,
            llm_provider=llm_provider,
            updated_at=func.now(),
        ).returning(exception_cases.c.id)
    )
    if updated.first() is None:
        return False
    cleared = await session.execute(
        update(idempotency_records).where(
            idempotency_records.c.tenant_id == tenant_id,
            idempotency_records.c.scope == "webhook_invoice",
            idempotency_records.c.idempotency_key == idempotency_key,
            idempotency_records.c.attempt_generation == generation,
            idempotency_records.c.outcome == "IN_FLIGHT",
        ).values(response_json=null()).returning(idempotency_records.c.id)
    )
    if cleared.first() is None:
        await session.rollback()
        return False
    await append_audit_event(
        session,
        tenant_id=tenant_id,
        case_id=case_id,
        actor_sub=actor_sub,
        actor_role=actor_role,
        action="INTAKE_CORRECTION_ADMITTED",
        reason="Corrected invoice admitted after deterministic precision rejection",
        before_state={
            "status": "POLICY_BLOCKED",
            "pause_reason": "FINANCIAL_PRECISION_EXCEEDED",
            "checkpoint_version": 1,
        },
        after_state={"status": "INGESTING", "checkpoint_version": 2},
        policy_version=policy_version,
        checkpoint_ref=checkpoint_id,
        idempotency_key=idempotency_key,
    )
    return True
