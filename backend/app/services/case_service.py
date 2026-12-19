"""Tenant-scoped reconciliation case ingestion, query, HITL resume, and audit services."""

import asyncio
import hmac
import logging
import weakref
from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, cast
from uuid import UUID, uuid4

import httpx
from sqlalchemy import asc, desc, func, insert, null, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.case_schemas import (
    CaseDecisionRequest,
    WebhookInvoiceRequest,
    _decimal_string,
)
from app.api.errors import DomainError, ERPMatchPrecisionError, get_correlation_id
from app.auth.rbac import Principal, Role, get_capabilities
from app.config import get_settings
from app.db.checkpoint import CheckpointWriterBusy, checkpoint_saver
from app.db.idempotency_store import (
    ApprovalDispatch,
    authorize_erp_dispatch,
    complete_idempotency_record,
    find_accepted_erp_intent,
    lock_active_case_fence,
    lock_active_intake_fence,
    reconcile_unknown_record,
    recorded_erp_history_blocks_correction,
    reserve_erp_intent,
    reserve_idempotency_key,
    reserve_idempotency_key_in_session,
)
from app.db.models import (
    exception_cases,
    idempotency_records,
    protocol_installation,
    tenant_policies,
)
from app.db.session import get_demo_tenants, tenant_session
from app.domain.decimal_math import (
    Invoice,
    InvoiceLine,
    LineMatchResult,
    ThreeWayMatchResult,
    as_decimal,
    compute_three_way_match,
)
from app.domain.idempotency import compute_request_hash
from app.domain.injection_scanner import InjectionScanResult, InjectionStatus
from app.domain.policy_engine import (
    ApprovalIntentRecord,
    DuplicateApproverError,
    TenantPolicyConfig,
    evaluate_policy,
    validate_human_decision,
)
from app.domain.supplier_origin import WebhookOrigin, trusted_supplier_evidence
from app.graph.state import GraphDependencies, ReconciliationState, make_thread_id
from app.graph.workflow import (
    build_reconciliation_graph,
    resume_case_workflow,
    run_case_workflow,
)
from app.integrations.erp_client import ERPRetryExhaustedError, LegacyERPClient
from app.integrations.llm_provider import get_llm_provider
from app.integrations.retrieval import retrieve_contract_clauses
from app.integrations.tracing import build_timeline_event
from app.services.audit_service import _row_dict, append_audit_event, list_audit_events
from app.services.policy_service import get_tenant_policy
from app.services.precision_admission import (
    CorrectionFenceLostError,
    admit_precision_correction_in_session,
    pre_admission_busy_response,
    validate_precision_rejection_checkpoint,
)

_VALID_STATUSES = {
    "HITL_PAUSED",
    "AUTO_APPROVED",
    "APPROVED_POSTED",
    "POLICY_BLOCKED",
    "ESCALATED",
    "RESOLVED_SHORT_PAY",
    "RESOLVED_CREDIT_MEMO",
}
_VALID_SLA_FILTERS = {"all", "overdue", "due_soon"}
_VALID_SORTS = {"sla_asc", "variance_desc", "updated_desc"}
_STALE_IN_FLIGHT_SECONDS = 120


def _validate_invoice_derived_precision(request: WebhookInvoiceRequest) -> None:
    """Reject derived invoice sums that overflow Numeric(18,4) before touching DB."""
    lines = [
        InvoiceLine(
            str(item.line_number),
            item.sku,
            item.quantity,
            item.unit_price,
            request.currency,
        )
        for item in request.line_items
    ]
    match = compute_three_way_match(
        Invoice(
            request.currency,
            lines,
            request.invoice_total,
            request.tax_amount,
        )
    )
    for amount in (
        match.line_subtotal,
        match.expected_header_total,
        match.header_reconciliation_delta,
        match.invoice_total,
        match.exposure_amount,
    ):
        exponent = amount.as_tuple().exponent
        if (
            not isinstance(exponent, int)
            or abs(amount) >= Decimal(10) ** 14
            or exponent < -4
        ):
            raise DomainError(
                422,
                "FINANCIAL_PRECISION_EXCEEDED",
                "Calculated financial value exceeds supported precision",
            )


class _StaleCheckpointError(Exception):
    pass


_LOOP_CASE_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Lock]
] = weakref.WeakKeyDictionary()


def _case_lock(tenant_id: UUID | str, case_id: UUID | str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _LOOP_CASE_LOCKS.setdefault(loop, {})
    key = (str(tenant_id), str(case_id))
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


def get_erp_transport() -> httpx.AsyncBaseTransport | None:
    """Return optional custom HTTPX transport (overridden in tests for ASGI ERP)."""
    return None


def validate_idempotency_key(raw: str) -> str:
    """Validate required X-Idempotency-Key header format without raising uncaught 500s."""
    if (
        not isinstance(raw, str)
        or not raw
        or len(raw) > 128
        or any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in raw)
    ):
        raise DomainError(
            422,
            "INVALID_IDEMPOTENCY_KEY",
            "X-Idempotency-Key must be 1-128 printable ASCII characters without whitespace",
        )
    return raw


@dataclass(frozen=True)
class IngestOutcome:
    response: dict[str, Any]
    audit_event_id: str
    erp_retry_count: int


class _RetrieverAdapter:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession] | None
    ) -> None:
        self._session_factory = session_factory

    async def retrieve_clauses(
        self,
        tenant_id: str,
        *,
        query_text: str,
        vendor_name: str | None = None,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        return await retrieve_contract_clauses(
            tenant_id,
            query_text=query_text,
            vendor_name=vendor_name,
            top_k=top_k,
            session_factory=self._session_factory,
        )


class _CaseFenceLost(Exception):
    pass


class _IntakeFenceLost(Exception):
    pass


class _IdempotencyAdapter:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession] | None,
        case_fence: tuple[str, int] | None = None,
        intake_fence: tuple[str, int] | None = None,
        approval: ApprovalDispatch | None = None,
        owner_case_id: str | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._case_fence = case_fence
        self._intake_fence = intake_fence
        self._approval = approval
        self._owner_case_id = owner_case_id

    async def find_accepted(
        self, tenant_id: str, key: str, payload: dict[str, Any],
    ) -> dict[str, Any] | None:
        return await find_accepted_erp_intent(
            tenant_id, key, payload, session_factory=self._session_factory,
        )

    async def reserve(
        self, tenant_id: str, scope: str, key: str, payload: dict[str, Any],
        *, expected_policy_version: int,
    ) -> dict[str, Any]:
        result = await reserve_erp_intent(
            tenant_id, scope, key, payload, expected_policy_version=expected_policy_version,
            case_fence=self._case_fence, intake_fence=self._intake_fence, session_factory=self._session_factory,
            owner_case_id=self._owner_case_id,
        )
        if result["action"] == "CASE_FENCE_LOST":
            raise _CaseFenceLost
        if result["action"] == "INTAKE_FENCE_LOST":
            raise _IntakeFenceLost
        return result

    async def authorize_dispatch(
        self, tenant_id: str, scope: str, key: str, payload: dict[str, Any],
        *, attempt_generation: int,
    ) -> bool:
        return await authorize_erp_dispatch(
            tenant_id, scope, key, payload, attempt_generation=attempt_generation,
            case_fence=self._case_fence, intake_fence=self._intake_fence,
            approval=self._approval,
            session_factory=self._session_factory,
        )

    async def complete(
        self,
        tenant_id: str,
        scope: str,
        key: str,
        payload: dict[str, Any],
        outcome: str,
        *,
        attempt_generation: int,
        erp_posting_id: str | None = None,
        response: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await complete_idempotency_record(
            tenant_id,
            scope,
            key,
            payload,
            outcome,
            attempt_generation=attempt_generation,
            erp_posting_id=erp_posting_id,
            response=response,
            session_factory=self._session_factory,
        )

    async def reconcile_unknown(
        self,
        tenant_id: str,
        scope: str,
        key: str,
        payload: dict[str, Any],
        outcome: str,
        *,
        attempt_generation: int,
        erp_posting_id: str | None = None,
        response: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await reconcile_unknown_record(
            tenant_id,
            scope,
            key,
            payload,
            outcome,
            attempt_generation=attempt_generation,
            erp_posting_id=erp_posting_id,
            response=response,
            session_factory=self._session_factory,
        )


async def resolve_tenant_info(
    tenant_id: UUID | str,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, str]:
    """Resolve verified tenant metadata via SECURITY DEFINER directory helper."""
    tid = str(UUID(str(tenant_id)))
    tenants = await get_demo_tenants(session_factory=session_factory)
    tenant = next((item for item in tenants if str(item["id"]) == tid), None)
    if tenant is None:
        raise DomainError(404, "TENANT_NOT_FOUND", "Tenant not found")
    return {
        "id": str(tenant["id"]),
        "slug": str(tenant["slug"]),
        "short_code": str(tenant["short_code"]),
        "name": str(tenant["name"]),
    }


class _PolicyLoader:
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession] | None
    ) -> None:
        self._session_factory = session_factory

    async def __call__(self, tenant_id: str) -> dict[str, Any]:
        return await get_tenant_policy(tenant_id, session_factory=self._session_factory)


def _build_graph_deps(
    erp_client: LegacyERPClient,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    scanner_available: bool = True,
    case_fence: tuple[str, int] | None = None,
    intake_fence: tuple[str, int] | None = None,
    approval: ApprovalDispatch | None = None,
    owner_case_id: str | None = None,
) -> GraphDependencies:
    return GraphDependencies(
        erp=erp_client,
        retriever=_RetrieverAdapter(session_factory),
        llm=get_llm_provider(),
        policy_loader=_PolicyLoader(session_factory),
        idempotency=_IdempotencyAdapter(session_factory, case_fence, intake_fence, approval, owner_case_id),
        scanner_available=scanner_available,
    )


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC).isoformat()
    return value.astimezone(UTC).isoformat()


def _decimal_text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _safe_int_ms(raw: Any) -> int:
    if raw is None:
        return 0
    return max(0, int(Decimal(str(raw)).to_integral_value()))


def _sanitize_erp_attempts(raw_attempts: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw_attempts, list) or not raw_attempts:
        return None
    cleaned: list[dict[str, Any]] = []
    for item in raw_attempts:
        if not isinstance(item, dict):
            continue
        cleaned.append(
            {
                "operation": str(item.get("operation", "")),
                "attempt": int(item.get("attempt", 1)),
                "status_code": item.get("status_code"),
                "schema_version": item.get("schema_version"),
                "schema_normalized": bool(item.get("schema_normalized", False)),
                "duration_ms": _safe_int_ms(item.get("duration_ms")),
                "detail": str(item.get("detail", "")),
            }
        )
    return cleaned or None


def _project_timeline(
    raw_events: list[dict[str, Any]],
    *,
    provider: str,
    thread_id: str,
    status: str,
    pause_reason: str | None,
    policy_version: int,
    pending_interrupt: bool = False,
) -> list[dict[str, Any]]:
    timeline: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_events, start=1):
        event_name = str(raw.get("event", "NODE"))
        attempts = _sanitize_erp_attempts(raw.get("attempts"))
        attempt_num = max((item["attempt"] for item in attempts or []), default=1)
        reason = str(raw.get("reason", ""))
        node_provider = "deterministic"
        if event_name == "ERP_MATCHED" and attempts:
            retries = sum(1 for a in attempts if a["detail"] != "success")
            normalized = any(a["schema_normalized"] for a in attempts)
            parts: list[str] = []
            if retries:
                parts.append(f"ERP transient retries={retries}")
            if normalized:
                parts.append("normalized legacy v1 PO schema")
            reason = "; ".join(parts) if parts else "3-way ERP evidence fetched"
        elif event_name == "TEXT_SCANNED":
            reason = f"Untrusted text scan verdict: {raw.get('status', 'CLEAN')}"
        elif event_name == "HUMAN_DECISION":
            reason = f"Actor {raw.get('actor_sub', '')} submitted {raw.get('decision', '')}"
        elif event_name == "POLICY_BLOCKED":
            reason = pause_reason or "Deterministic policy blocked case"
        elif event_name == "ESCALATED":
            reason = "Escalated for manual resolution"
        elif event_name == "ERP_POSTED":
            reason = "ERP write-back acknowledged"
        elif event_name == "ERP_UNKNOWN_OUTCOME":
            reason = (
                "ERP receipt payload did not match the authorized resolution"
                if reason == "ERP_RECEIPT_PAYLOAD_MISMATCH"
                else "ERP write-back outcome requires reconciliation"
            )
        elif event_name == "LLM_PROPOSED":
            node_provider = provider
        entry = build_timeline_event(
            cursor_seq=index,
            node_name=event_name.lower(),
            state="completed",
            attempt=attempt_num,
            duration_ms=0,
            verdict=str(raw.get("status", status)),
            reason=reason,
            provider=node_provider,
            trace_id=thread_id,
            trace_url=None,
            interrupt_payload=None,
        )
        entry["started_at"] = str(raw.get("at") or entry["started_at"])
        entry["duration_ms"] = 0
        if attempts is not None:
            entry["erp_attempts"] = attempts
        timeline.append(entry)
    if status == "HITL_PAUSED" and pending_interrupt:
        timeline.append(
            {
                **build_timeline_event(
                    cursor_seq=len(timeline) + 1,
                    node_name="human_approval_gate",
                    state="paused",
                    attempt=1,
                    duration_ms=0,
                    verdict="HITL_PAUSED",
                    reason=pause_reason or "Human review required",
                    provider="deterministic",
                    trace_id=thread_id,
                    trace_url=None,
                    interrupt_payload={
                        "required_role": "finance_approver",
                        "checkpoint_ref": thread_id,
                        "policy_reason": pause_reason or "HITL_PAUSED",
                        "policy_version": policy_version,
                    },
                ),
                "duration_ms": 0,
            }
        )
    return timeline


def _project_ledger_lines(
    match_data: dict[str, Any],
    line_meta: dict[str, dict[str, str | None]],
    citations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    default_clause = str(citations[0]["clause_id"]) if citations else None
    clause_ids = {str(c.get("clause_id", "")) for c in citations}
    projected: list[dict[str, Any]] = []
    for line in match_data.get("lines", []):
        raw_id = str(line.get("line_id", ""))
        formatted_id = f"L-{int(raw_id):02d}" if raw_id.isdigit() else raw_id or "L-01"
        meta = line_meta.get(raw_id) or line_meta.get(str(line.get("sku", ""))) or {}
        po_qty = line.get("po_qty")
        po_price = line.get("po_unit_price")
        po_amt = line.get("po_amount")
        receipt_qty = line.get("receipt_qty")
        evidence_status = str(line.get("evidence_status", "MATCHED"))
        qty_delta = line.get("received_qty_delta")
        if evidence_status == "MISSING_EVIDENCE":
            verdict = "MISSING_EVIDENCE"
            linked = "DELIVERY-1" if "DELIVERY-1" in clause_ids else default_clause
        elif evidence_status == "NOT_APPLICABLE":
            verdict = "NOT_APPLICABLE"
            linked = default_clause
        elif evidence_status == "VARIANCE":
            if qty_delta is not None and Decimal(str(qty_delta)) != 0:
                verdict = "QTY_VARIANCE"
                linked = "DELIVERY-1" if "DELIVERY-1" in clause_ids else default_clause
            else:
                verdict = "PRICE_VARIANCE"
                linked = "PRICE-1" if "PRICE-1" in clause_ids else default_clause
        else:
            verdict = "MATCHED"
            linked = default_clause
        projected.append(
            {
                "line_id": formatted_id,
                "sku": str(line.get("sku", "")),
                "description": meta.get("description"),
                "unit": meta.get("unit"),
                "invoice_qty": str(line["invoice_qty"]),
                "invoice_unit_price": str(line["invoice_unit_price"]),
                "invoice_amount": str(line["invoice_amount"]),
                "po_qty": str(po_qty) if po_qty is not None else None,
                "po_unit_price": str(po_price) if po_price is not None else None,
                "po_amount": str(po_amt) if po_amt is not None else None,
                "receipt_qty": str(receipt_qty) if receipt_qty is not None else None,
                "receipt_amount": None,
                "unit_price_pct_delta": (
                    str(line["unit_price_pct_delta"])
                    if line.get("unit_price_pct_delta") is not None
                    else None
                ),
                "amount_delta": (
                    str(line["amount_delta"])
                    if line.get("amount_delta") is not None
                    else None
                ),
                "received_qty_delta": (
                    str(qty_delta) if qty_delta is not None else None
                ),
                "evidence_status": evidence_status,
                "verdict": verdict,
                "linked_clause_id": linked,
            }
        )
    return projected


def _project_email(
    request_email: dict[str, Any] | None, result: dict[str, Any]
) -> dict[str, Any] | None:
    if request_email is None:
        return None
    scan = result.get("scan") or {}
    sanitized = str(scan.get("sanitized_text", ""))
    detector_reason = scan.get("email_detector_reason", scan.get("detector_reason"))
    return {
        "message_id": str(request_email["message_id"]),
        "sender": str(request_email["sender"]),
        "received_at": str(request_email["received_at"]),
        "subject": str(request_email["subject"]),
        "untrusted_label": "Untrusted vendor text",
        "injection_status": str(scan.get("email_status", result.get("injection_status", "CLEAN"))),
        "detector_reason": str(detector_reason) if detector_reason else None,
        "scanned_at": str(scan["scanned_at"]) if scan.get("scanned_at") else None,
        "sanitized_excerpt": sanitized[:240],
        "full_plain_text_redacted": sanitized,
        "raw_span_reveal_allowed": True,
        "redacted_spans": [str(span) for span in scan.get("redacted_spans", [])],
    }


def _opt_dec(val: Any) -> Decimal | None:
    return Decimal(str(val)) if val is not None else None


def _build_match_object(data: dict[str, Any]) -> ThreeWayMatchResult:
    lines: list[LineMatchResult] = []
    for raw_line in data["lines"]:
        lines.append(
            LineMatchResult(
                line_id=str(raw_line["line_id"]),
                sku=str(raw_line["sku"]),
                invoice_qty=Decimal(str(raw_line["invoice_qty"])),
                invoice_unit_price=Decimal(str(raw_line["invoice_unit_price"])),
                invoice_amount=Decimal(str(raw_line["invoice_amount"])),
                po_qty=_opt_dec(raw_line.get("po_qty")),
                po_unit_price=_opt_dec(raw_line.get("po_unit_price")),
                po_amount=_opt_dec(raw_line.get("po_amount")),
                receipt_qty=_opt_dec(raw_line.get("receipt_qty")),
                amount_delta=_opt_dec(raw_line.get("amount_delta")),
                received_qty_delta=_opt_dec(raw_line.get("received_qty_delta")),
                unit_price_delta=_opt_dec(raw_line.get("unit_price_delta")),
                unit_price_pct_delta=_opt_dec(raw_line.get("unit_price_pct_delta")),
                unit_price_pct_status=cast(
                    Literal["APPLICABLE", "NOT_APPLICABLE", "MISSING_EVIDENCE"],
                    str(raw_line["unit_price_pct_status"]),
                ),
                eligible_payable_amount=Decimal(
                    str(raw_line["eligible_payable_amount"])
                ),
                evidence_status=cast(
                    Literal[
                        "MATCHED", "VARIANCE", "MISSING_EVIDENCE", "NOT_APPLICABLE"
                    ],
                    str(raw_line["evidence_status"]),
                ),
                identifier_conflict=bool(raw_line.get("identifier_conflict", False)),
                conflict_reason=(
                    str(raw_line["conflict_reason"])
                    if raw_line.get("conflict_reason") is not None
                    else None
                ),
            )
        )
    return ThreeWayMatchResult(
        currency=str(data["currency"]),
        lines=lines,
        invoice_total=Decimal(str(data["invoice_total"])),
        matched_payable_total=Decimal(str(data["matched_payable_total"])),
        variance_amount=Decimal(str(data["variance_amount"])),
        variance_pct=_opt_dec(data.get("variance_pct")),
        has_missing_evidence=bool(data["has_missing_evidence"]),
        line_subtotal=Decimal(str(data["line_subtotal"])),
        expected_header_total=Decimal(str(data["expected_header_total"])),
        header_reconciliation_delta=Decimal(str(data["header_reconciliation_delta"])),
        header_reconciled=bool(data["header_reconciled"]),
        line_variance_total=Decimal(str(data["line_variance_total"])),
        has_line_variance=bool(data["has_line_variance"]),
        exposure_amount=Decimal(str(data["exposure_amount"])),
    )


def _variance_basis(match_data: dict[str, Any]) -> str:
    if match_data.get("has_missing_evidence"):
        return "missing_erp_evidence"
    if match_data.get("header_reconciled") is False:
        return "header_reconciliation"
    if match_data.get("has_line_variance"):
        return "three_way_line_delta"
    return "exact_three_way_match"


def _compute_sla(status: str, now: datetime) -> datetime | None:
    if status == "HITL_PAUSED":
        return now + timedelta(hours=24)
    if status == "POLICY_BLOCKED":
        return now + timedelta(hours=4)
    return None


def _case_pause_reason(row: dict[str, Any]) -> str | None:
    reason: str | None = row.get("pause_reason")
    if reason == "SUPPLIER_MISMATCH":
        evidence = row.get("ledger_json") or {}
        if (
            evidence.get("supplier_evidence_verified") is True
            and evidence.get("supplier_mismatch") is False
            and not trusted_supplier_evidence(evidence)
        ):
            return "SUPPLIER_IDENTITY_UNVERIFIED"
    return reason


_UNKNOWN_ERP_TIMELINE_NODES = frozenset({
    "erp_unknown_outcome",
    "erp_receipt_payload_mismatch",
})
_RECONCILED_ERP_TIMELINE_NODES = frozenset({
    "erp_receipt_reconciled",
    "erp_posted",
})


def _escalation_pause_reason(
    pause_reason: str | None, timeline: list[dict[str, Any]],
) -> str | None:
    """Keep explicit unknown ERP outcomes visible on escalated cases until reconciled."""
    if pause_reason not in ("UNKNOWN_OUTCOME", "RECONCILE_UNKNOWN"):
        return None
    latest_unknown_seq = -1
    latest_reconciled_seq = -1
    for index, event in enumerate(timeline):
        if not isinstance(event, dict):
            continue
        node_name = str(event.get("node_name") or "").lower()
        cursor_seq = event.get("cursor_seq")
        seq = cursor_seq if type(cursor_seq) is int else index + 1
        if (
            node_name in _UNKNOWN_ERP_TIMELINE_NODES
            or event.get("verdict") == "UNKNOWN_OUTCOME"
        ):
            latest_unknown_seq = max(latest_unknown_seq, seq)
        elif node_name in _RECONCILED_ERP_TIMELINE_NODES:
            latest_reconciled_seq = max(latest_reconciled_seq, seq)
    if latest_reconciled_seq >= 0 and latest_reconciled_seq >= latest_unknown_seq:
        return None
    return pause_reason


def _summarize_case(row: dict[str, Any], *, live_policy_version: int) -> dict[str, Any]:
    ledger_json = row.get("ledger_json") or {}
    row_policy = int(row["policy_version"])
    status = str(row["status"])
    approvals = list(row.get("approvals_json") or [])
    if status == "HITL_PAUSED" and row_policy != live_policy_version:
        approvals = []
    return {
        "id": str(row["id"]),
        "external_invoice_id": str(row["external_invoice_id"]),
        "vendor_name": str(row["vendor_name"]),
        "po_number": row.get("po_number"),
        "currency": str(row["currency"]),
        "invoice_total": _decimal_text(row["invoice_total"]) or "0",
        "matched_payable_total": _decimal_text(row.get("matched_payable_total")),
        "variance_amount": _decimal_text(row.get("variance_amount")),
        "variance_pct": _decimal_text(row.get("variance_pct")),
        "variance_basis": str(
            ledger_json.get("variance_basis", "exact_three_way_match")
        ),
        "status": status,
        "pause_reason": _case_pause_reason(row),
        "policy_version": live_policy_version if status == "HITL_PAUSED" else row_policy,
        "evaluated_policy_version": row_policy,
        "checkpoint_version": int(row["checkpoint_version"]),
        "sla_deadline_at": _iso(row.get("sla_deadline_at")),
        "approvals_received": approvals,
        "required_approvals": int(row["required_approvals"]),
        "injection_status": str(row["injection_status"]),
        "erp_posting_id": ledger_json.get("erp_posting_id"),
        "synthetic_demo_data": bool(row["synthetic_demo_data"]),
        "llm_provider": str(row["llm_provider"]),
        "llm_proposal": ledger_json.get("llm_proposal"),
        "created_at": _iso(row.get("created_at")) or "",
        "updated_at": _iso(row.get("updated_at")) or "",
    }


def _clean_capabilities(
    role: Role,
    *,
    case_status: str | None = None,
    injection_status: str | None = None,
    pause_reason: str | None = None,
    supplier_evidence_verified: bool | None = None,
    actor_sub: str | None = None,
    approvals_received: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, bool], dict[str, str]]:
    caps = get_capabilities(
        role,
        demo_mode=get_settings().demo_mode,
        case_status=case_status,
        injection_status=injection_status,
        actor_sub=actor_sub,
        approvals_received=approvals_received,
    )
    locks: dict[str, str] = dict(caps.pop("lock_reasons"))
    if pause_reason in ("UNKNOWN_OUTCOME", "SUPPLIER_MISMATCH", "SUPPLIER_IDENTITY_UNVERIFIED") or (
        case_status == "HITL_PAUSED" and supplier_evidence_verified is False
        and injection_status == "CLEAN"
    ):
        reason = (
            "ERP outcome requires reconciliation" if pause_reason == "UNKNOWN_OUTCOME"
            else "Supplier identity requires reconciliation"
        )
        for action in ("approve_post", "short_pay", "request_credit_memo"):
            caps[action] = False
            locks[action] = reason
    if (
        case_status is not None
        and caps.get("escalate")
        and case_status not in ("HITL_PAUSED", "POLICY_BLOCKED")
    ):
        caps["escalate"] = False
        locks["escalate"] = "Case is already resolved or escalated"
    return {k: bool(v) for k, v in caps.items()}, locks


def _policy_deferral_error(case_id: UUID, policy_version: int, checkpoint_version: int) -> DomainError:
    return DomainError(
        409, "STALE_CASE_CONFLICT",
        "Policy changed before posting. The case was escalated for manual review.",
        {"case_id": str(case_id), "current_policy_version": policy_version,
         "current_checkpoint_version": checkpoint_version, "status": "ESCALATED"},
    )


def _workflow_outcome_error(
    pause_reason: str | None, *, idempotency_key: str, erp_key: str, case_id: UUID,
    policy_version: int, checkpoint_version: int, status: str,
) -> DomainError | None:
    if pause_reason == "POLICY_CHANGED":
        if status != "ESCALATED":
            return DomainError(409, "STALE_CASE_CONFLICT", "Policy changed; refresh and review again")
        return _policy_deferral_error(case_id, policy_version, checkpoint_version)
    if pause_reason in ("UNKNOWN_OUTCOME", "RECONCILE_UNKNOWN"):
        return DomainError(
            504, "ERP_OUTCOME_UNKNOWN", "ERP outcome requires reconciliation",
            {"idempotency_key": idempotency_key, "erp_idempotency_key": erp_key,
             "case_id": str(case_id)},
        )
    if pause_reason == "ERP_REJECTED":
        return DomainError(502, "ERP_REJECTED", "ERP resolution could not be completed")
    if str(pause_reason).startswith("CONFLICT_"):
        return DomainError(409, "ERP_POST_DEFERRED", "ERP resolution could not be completed")
    return None


async def _checkpoint_identity(graph: Any, thread_id: str) -> tuple[str | None, str | None]:
    snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    checkpoint_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
    interrupts = tuple(snapshot.interrupts)
    if len(interrupts) != 1:
        return None, None
    interrupt_id = getattr(interrupts[0], "id", None)
    if not isinstance(checkpoint_id, str) or not isinstance(interrupt_id, str):
        return None, None
    return checkpoint_id, interrupt_id


async def _precision_checkpoint_link(
    graph: Any, saver: Any, thread_id: str, expected: ReconciliationState,
) -> dict[str, Any] | None:
    """Capture only a completed, exact root checkpoint for this intake attempt."""
    try:
        root = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        latest = await saver.aget_tuple(root)
        if latest is None or latest.pending_writes:
            return None
        checkpoint_id = latest.checkpoint.get("id")
        config = latest.config.get("configurable", {})
        if (not isinstance(checkpoint_id, str) or not checkpoint_id
                or config.get("thread_id") != thread_id
                or config.get("checkpoint_ns", "") != ""
                or config.get("checkpoint_id") != checkpoint_id):
            return None
        pinned = {"configurable": {"thread_id": thread_id, "checkpoint_ns": "",
                                   "checkpoint_id": checkpoint_id}}
        exact = await saver.aget_tuple(pinned)
        snapshot = await graph.aget_state(pinned)
        newest = await saver.aget_tuple(root)
        snapshot_config = snapshot.config.get("configurable", {})
        state = snapshot.values
        if (exact is None or newest is None or exact.checkpoint.get("id") != checkpoint_id
                or newest.checkpoint.get("id") != checkpoint_id
                or exact.pending_writes or newest.pending_writes
                or snapshot_config.get("thread_id") != thread_id
                or snapshot_config.get("checkpoint_ns", "") != ""
                or snapshot_config.get("checkpoint_id") != checkpoint_id
                or snapshot.next or snapshot.interrupts or snapshot.tasks
                or state.get("tenant_id") != expected.get("tenant_id")
                or state.get("case_id") != expected.get("case_id")
                or state.get("invoice", {}).get("invoice_id") != expected["invoice"]["invoice_id"]
                or state.get("supplier_origin") != expected.get("supplier_origin")
                or state.get("checkpoint_version") != expected.get("checkpoint_version")
                or state.get("intake_attempt") != expected.get("intake_attempt")
                or state.get("rejection_outcome") != "erp_match_precision_v1"
                or state.get("status") != "INTAKE_REJECTED"
                or state.get("pause_reason") != "FINANCIAL_PRECISION_EXCEEDED"
                or type(state.get("required_approvals")) is not int
                or state.get("required_approvals") != 0
                or state.get("approvals_received") != []
                or state.get("human_decision") is not None
                or state.get("erp_posting_id") is not None):
            return None
        return {"version": 1, "thread_id": thread_id, "checkpoint_ns": "",
                "checkpoint_id": checkpoint_id, **expected["intake_attempt"]}
    except Exception:  # noqa: BLE001 -- preserve rejection when optional evidence fails
        logging.getLogger(__name__).warning("Precision checkpoint evidence unavailable")
        return None


async def _complete_in_session(
    session: AsyncSession, tenant_id: UUID, scope: str, key: str,
    payload: dict[str, Any], generation: int, outcome: str,
    *, response: dict[str, Any] | None = None, posting: str | None = None,
) -> None:
    result = await session.execute(
        update(idempotency_records).where(
            idempotency_records.c.tenant_id == tenant_id,
            idempotency_records.c.scope == scope,
            idempotency_records.c.idempotency_key == key,
            idempotency_records.c.request_hash == compute_request_hash(payload),
            idempotency_records.c.attempt_generation == generation,
            idempotency_records.c.outcome == "IN_FLIGHT",
        ).values(outcome=outcome, response_json=null() if response is None else response,
                 erp_posting_id=posting, updated_at=func.now()).returning(idempotency_records.c.id)
    )
    if result.first() is None:
        raise RuntimeError("idempotency transition rejected")


async def _recover_late_erp_receipt(
    tenant_id: UUID, tenant_short_code: str, invoice_id: str, key: str,
    original: dict[str, Any], *, actor_sub: str, actor_role: str,
    erp_transport: httpx.AsyncBaseTransport | None,
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> tuple[dict[str, Any], str] | None:
    link = (original.get("response_json") or {}).get("recovery_link")
    if not isinstance(link, dict):
        return None
    case_ref = link.get("case_id")
    checkpoint_id = link.get("checkpoint_id")
    erp_generation = link.get("erp_generation")
    if (not isinstance(case_ref, str) or not isinstance(checkpoint_id, str)
            or type(erp_generation) is not int or erp_generation < 1):
        return None
    try:
        case_id = UUID(case_ref)
    except ValueError:
        return None
    scope = original["scope"]
    is_intake = scope == "webhook_invoice"
    if not is_intake and scope != f"decision:{case_id}":
        return None
    case_version = link.get("case_version", 1) if is_intake else link.get("case_version")
    if type(case_version) is not int or case_version < 1:
        return None
    erp_action = "AUTO_APPROVED" if is_intake else "APPROVE_POST"
    posted_status = "AUTO_APPROVED" if is_intake else "APPROVED_POSTED"
    thread_id = make_thread_id(tenant_id, case_id)
    erp_key = f"case:{case_id}"
    intent_match = (
        idempotency_records.c.tenant_id == tenant_id,
        idempotency_records.c.scope == "erp_resolution",
        idempotency_records.c.idempotency_key == erp_key,
        idempotency_records.c.attempt_generation == erp_generation,
        idempotency_records.c.outcome == "UNKNOWN",
    )
    async with tenant_session(tenant_id, session_factory=session_factory) as session:
        intent = (await session.execute(
            select(idempotency_records).where(*intent_match)
        )).mappings().first()
    if intent is None:
        return None
    evidence = intent["response_json"] or {}
    expected_digest = evidence.get("wire_digest")
    if evidence.get("action") != erp_action or not isinstance(expected_digest, str):
        return None
    settings = get_settings()
    try:
        async with LegacyERPClient(
            settings.legacy_erp_base_url, settings.legacy_erp_api_key,
            transport=erp_transport or get_erp_transport(),
        ) as erp, asyncio.timeout(2):
            receipt = await erp.get_posting_receipt(str(tenant_id), invoice_id, erp_key)
    except (httpx.HTTPError, ERPRetryExhaustedError, TimeoutError, ValueError):
        return None
    if receipt is None:
        return None
    digest_matches = hmac.compare_digest(receipt["payload_hash"], expected_digest)
    posting = receipt["erp_posting_id"]
    response: dict[str, Any] = {
        "tenant_id": str(tenant_id), "tenant_short_code": tenant_short_code,
        "actor_role": actor_role, "case_id": str(case_id), "status": posted_status,
        "idempotency_outcome": "ACCEPTED", "idempotency_key": key,
    }
    try:
        async with AsyncExitStack() as locks:
            fence_generation = None
            if not is_intake:
                _, _, fence_generation = await locks.enter_async_context(
                    _case_decision_fence(tenant_id, case_id, session_factory=session_factory)
                )
            saver = await locks.enter_async_context(
                checkpoint_saver(ddl=False, exclusive_thread_id=thread_id)
            )
            checkpoint = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
            if checkpoint is None or checkpoint.checkpoint["id"] != checkpoint_id:
                return None
            async with tenant_session(tenant_id, session_factory=session_factory) as session:
                if fence_generation is not None and not await lock_active_case_fence(
                    session, tenant_id, str(case_id), fence_generation
                ):
                    return None
                original_row = (await session.execute(
                    select(idempotency_records).where(
                        idempotency_records.c.tenant_id == tenant_id,
                        idempotency_records.c.id == original["id"],
                        idempotency_records.c.scope == scope,
                        idempotency_records.c.idempotency_key == key,
                        idempotency_records.c.attempt_generation == original["attempt_generation"],
                        idempotency_records.c.request_hash == original["request_hash"],
                    ).with_for_update()
                )).mappings().first()
                if original_row is None or original_row["outcome"] != "UNKNOWN":
                    return None
                stored_result = original_row["response_json"] or {}
                if stored_result.get("recovery_link") != link:
                    return None
                current_intent = (await session.execute(
                    select(idempotency_records).where(*intent_match).with_for_update()
                )).mappings().first()
                if (current_intent is None or current_intent["id"] != intent["id"]
                        or current_intent["request_hash"] != intent["request_hash"]
                        or current_intent["response_json"] != evidence):
                    return None
                case = (await session.execute(
                    select(exception_cases).where(
                        exception_cases.c.tenant_id == tenant_id, exception_cases.c.id == case_id,
                        exception_cases.c.external_invoice_id == invoice_id,
                        exception_cases.c.workflow_thread_id == thread_id,
                        exception_cases.c.status == "HITL_PAUSED",
                        exception_cases.c.pause_reason == "UNKNOWN_OUTCOME",
                        exception_cases.c.checkpoint_version == case_version,
                    ).with_for_update()
                )).mappings().first()
                if case is None:
                    return None
                timeline = list(case["timeline_json"])
                if not digest_matches:
                    diagnostic = "ERP_RECEIPT_PAYLOAD_MISMATCH"
                    if stored_result.get("receipt_diagnostic") == diagnostic:
                        return None
                    reason = "ERP receipt payload did not match the authorized resolution"
                    timeline.append(build_timeline_event(
                        cursor_seq=len(timeline) + 1, node_name=diagnostic.lower(),
                        state="completed", verdict="UNKNOWN_OUTCOME", duration_ms=0,
                        reason=reason, trace_id=thread_id,
                    ))
                    await session.execute(
                        update(exception_cases).where(exception_cases.c.id == case_id)
                        .values(timeline_json=timeline, updated_at=func.now())
                    )
                    await session.execute(
                        update(idempotency_records).where(idempotency_records.c.id == original_row["id"])
                        .values(response_json={**stored_result, "receipt_diagnostic": diagnostic})
                    )
                    await append_audit_event(
                        session, tenant_id=tenant_id, case_id=case_id, actor_sub=actor_sub,
                        actor_role=actor_role, action=diagnostic, reason=reason,
                        policy_version=case["policy_version"], checkpoint_ref=thread_id,
                        idempotency_key=key,
                    )
                    return None
                timeline.append(build_timeline_event(
                    cursor_seq=len(timeline) + 1, node_name="erp_receipt_reconciled",
                    state="completed", verdict=posted_status, duration_ms=0,
                    reason="ERP receipt confirmed the original resolution", trace_id=thread_id,
                ))
                await session.execute(
                    update(exception_cases).where(exception_cases.c.id == case_id).values(
                        status=posted_status, pause_reason=None, checkpoint_version=case_version + 1,
                        ledger_json={**case["ledger_json"], "erp_posting_id": posting},
                        timeline_json=timeline, sla_deadline_at=None, updated_at=func.now(),
                    )
                )
                audit = await append_audit_event(
                    session, tenant_id=tenant_id, case_id=case_id, actor_sub=actor_sub,
                    actor_role=actor_role, action="ERP_RECEIPT_RECONCILED",
                    reason="ERP receipt confirmed the original resolution",
                    before_state={"status": "HITL_PAUSED", "pause_reason": "UNKNOWN_OUTCOME"},
                    after_state={"status": posted_status, "checkpoint_version": case_version + 1},
                    policy_version=case["policy_version"], checkpoint_ref=thread_id,
                    idempotency_key=key, erp_posting_id=posting,
                )
                audit_id = str(audit["event_id"])
                if is_intake:
                    response["workflow_thread_id"] = thread_id
                else:
                    response.update(
                        decision_outcome="POSTED_TO_ERP", erp_posting_id=posting,
                        approvals_received=case["approvals_json"],
                        required_approvals=case["required_approvals"], audit_event_id=audit_id,
                    )
                for row_id, stored_response in (
                    (current_intent["id"], evidence), (original_row["id"], response),
                ):
                    await session.execute(
                        update(idempotency_records).where(idempotency_records.c.id == row_id)
                        .values(outcome="ACCEPTED", erp_posting_id=posting, updated_at=func.now(),
                                response_json=stored_response)
                    )
    except CheckpointWriterBusy:
        return None
    except DomainError as exc:
        if exc.error_code != "CASE_DECISION_IN_PROGRESS":
            raise
        return None
    return response, audit_id


async def _accepted_after_recovery(
    tenant_id: UUID, original: dict[str, Any],
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> dict[str, Any] | None:
    # A concurrent exact retry may have recovered while this retry read the receipt.
    async with tenant_session(tenant_id, session_factory=session_factory) as session:
        accepted = (await session.execute(
            select(idempotency_records).where(
                idempotency_records.c.tenant_id == tenant_id,
                idempotency_records.c.id == original["id"],
                idempotency_records.c.request_hash == original["request_hash"],
                idempotency_records.c.attempt_generation == original["attempt_generation"],
                idempotency_records.c.outcome == "ACCEPTED",
            )
        )).mappings().first()
    return dict(accepted) if accepted is not None else None


async def ingest_invoice_webhook(
    tenant_id: UUID | str,
    *,
    actor_sub: str,
    actor_role: str,
    idempotency_key: str,
    request: WebhookInvoiceRequest,
    origin: WebhookOrigin = WebhookOrigin.BEARER,
    synthetic_demo_data: bool = False,
    erp_transport: httpx.AsyncBaseTransport | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    scanner_available: bool = True,
) -> IngestOutcome:
    """Ingest an invoice webhook idempotently, run LangGraph, and persist state + audit."""
    validate_idempotency_key(idempotency_key)
    tid = UUID(str(tenant_id))
    tenant_info = await resolve_tenant_info(tid, session_factory=session_factory)
    settings = get_settings()

    invoice_total_dec = as_decimal(request.invoice_total)
    subtotal_dec = as_decimal(request.subtotal)
    tax_dec = as_decimal(request.tax_amount)
    if invoice_total_dec < 0 or subtotal_dec < 0 or tax_dec < 0:
        raise DomainError(
            422, "INVALID_INVOICE_AMOUNTS", "Invoice amounts must be nonnegative"
        )
    _validate_invoice_derived_precision(request)

    invoice_payload = request.model_dump()
    if invoice_payload["vendor_code"] is None:
        del invoice_payload["vendor_code"]
    historical_hash = compute_request_hash({"tenant_id": str(tid), **invoice_payload})
    hash_payload = {"tenant_id": str(tid), **invoice_payload, "supplier_origin": origin.value}
    live_policy = await get_tenant_policy(tid, session_factory=session_factory)
    case_id = uuid4()
    thread_id = make_thread_id(tid, case_id)
    intake_checkpoint_version = 1
    existing_row: dict[str, Any] | None = None
    duplicate_conflict = False

    async with tenant_session(tid, session_factory=session_factory) as session:
        reservation = await reserve_idempotency_key_in_session(
            session,
            tid,
            "webhook_invoice",
            idempotency_key,
            hash_payload,
            stale_after_seconds=_STALE_IN_FLIGHT_SECONDS,
            historical_replay_hash=historical_hash,
        )
        action = reservation["action"]
        generation = int(reservation["attempt_generation"])
        if action in ("PROCEED_NEW", "RETRY_AFTER_FAILURE"):
            try:
                async with session.begin_nested():
                    await session.execute(
                        insert(exception_cases).values(
                            id=case_id,
                            tenant_id=tid,
                            external_invoice_id=request.external_invoice_id,
                            vendor_name=request.vendor_name,
                            po_number=request.po_number,
                            currency=request.currency,
                            invoice_total=invoice_total_dec,
                            status="INGESTING",
                            policy_version=int(live_policy["version"]),
                            checkpoint_version=1,
                            workflow_thread_id=thread_id,
                            injection_status="CLEAN",
                            required_approvals=1,
                            approvals_json=[],
                            ledger_json={
                                "intake_owner": {
                                    "idempotency_key": idempotency_key,
                                    "attempt_generation": generation,
                                }
                            },
                            citations_json=[],
                            email_json=None,
                            timeline_json=[],
                            synthetic_demo_data=synthetic_demo_data,
                            llm_provider=settings.llm_provider,
                        )
                    )
                    # Only a newly reserved first generation can establish case birth.
                    # The reservation touched idempotency_records before this epoch read.
                    if action == "PROCEED_NEW" and generation == 1:
                        epoch = (await session.execute(
                            select(protocol_installation.c.epoch)
                        )).scalar_one_or_none()
                        if epoch is not None:
                            birth = {
                                "version": 1, "epoch": str(epoch), "tenant_id": str(tid),
                                "case_id": str(case_id), "invoice_id": request.external_invoice_id,
                                "idempotency_key": idempotency_key, "generation": generation,
                            }
                            await session.execute(update(exception_cases).where(
                                exception_cases.c.tenant_id == tid, exception_cases.c.id == case_id,
                            ).values(ledger_json={
                                "intake_owner": {"idempotency_key": idempotency_key,
                                                 "attempt_generation": generation},
                                "intake_birth": birth,
                            }))
            except IntegrityError:
                duplicate_conflict = True
                row = (
                    (
                        await session.execute(
                            select(exception_cases).where(
                                exception_cases.c.tenant_id == tid,
                                exception_cases.c.external_invoice_id
                                == request.external_invoice_id,
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is not None:
                    existing_row = dict(row)

    if action == "RECONCILE_UNKNOWN":
        original = reservation["record"]
        recovered = await _recover_late_erp_receipt(
            tid, str(tenant_info["short_code"]), request.external_invoice_id, idempotency_key,
            original, actor_sub=actor_sub, actor_role=actor_role,
            erp_transport=erp_transport, session_factory=session_factory,
        )
        if recovered is not None:
            recovered_response, audit_id = recovered
            return IngestOutcome(response=recovered_response, audit_event_id=audit_id, erp_retry_count=0)
        accepted = await _accepted_after_recovery(tid, original, session_factory)
        if accepted is None:
            raise DomainError(
                504, "WEBHOOK_OUTCOME_UNKNOWN",
                "Previous webhook attempt ended with unknown outcome; reconcile before retrying",
                {"idempotency_key": idempotency_key},
            )
        reservation["record"] = accepted
        action = "REPLAY_RETURN_EXISTING"

    if action == "REPLAY_RETURN_EXISTING":
        stored = dict(reservation["record"].get("response_json") or {})
        if stored.get("deterministic_rejection") == "POLICY_CHANGED":
            raise _policy_deferral_error(
                UUID(stored["case_id"]), stored["policy_version"], stored["checkpoint_version"],
            )
        if stored.get("deterministic_rejection") == "FINANCIAL_PRECISION_EXCEEDED":
            raise DomainError(
                422, "FINANCIAL_PRECISION_EXCEEDED",
                "Calculated financial value exceeds supported precision",
                {"case_id": stored["case_id"]} if stored.get("case_id") else None,
            )
        existing_cid = stored.get("case_id")
        if existing_cid:
            async with tenant_session(tid, session_factory=session_factory) as session:
                latest_audit = await list_audit_events(
                    session, tenant_id=tid, case_id=existing_cid
                )
            audit_id = (
                str(latest_audit[-1]["event_id"]) if latest_audit else str(uuid4())
            )
        else:
            audit_id = str(uuid4())
        replay_resp = {
            **stored,
            "idempotency_outcome": "REPLAY_IGNORED",
            "tenant_id": str(tid),
            "tenant_short_code": tenant_info["short_code"],
            "actor_role": actor_role,
        }
        return IngestOutcome(response=replay_resp, audit_event_id=audit_id, erp_retry_count=0)
    if action == "CONFLICT_PAYLOAD_MISMATCH":
        raise DomainError(
            409,
            "IDEMPOTENCY_PAYLOAD_MISMATCH",
            "Idempotency key reused with a different webhook payload",
        )
    if action == "CONFLICT_IN_FLIGHT":
        raise DomainError(
            409,
            "IDEMPOTENCY_IN_FLIGHT",
            "Webhook ingestion with this idempotency key is already in flight",
        )

    async def release_intake_attempt(*, response: dict[str, Any] | None = None) -> None:
        async with tenant_session(tid, session_factory=session_factory) as session:
            if await lock_active_intake_fence(session, tid, idempotency_key, generation):
                await _complete_in_session(
                    session, tid, "webhook_invoice", idempotency_key,
                    hash_payload, generation, "FAILED", response=response,
                )

    saver_locks = AsyncExitStack()
    admitted_saver: Any = None
    try:
        if duplicate_conflict:
            owner = (existing_row.get("ledger_json") or {}).get("intake_owner", {}) if existing_row else {}
            duplicate_handled = False
            if (
                existing_row is not None
                and existing_row["status"] == "INGESTING"
                and action == "RETRY_AFTER_FAILURE"
                and owner.get("idempotency_key") == idempotency_key
                and int(owner.get("attempt_generation", -1)) < generation
            ):
                case_id = UUID(str(existing_row["id"]))
                thread_id = str(existing_row["workflow_thread_id"])
                intake_checkpoint_version = int(existing_row["checkpoint_version"])
                try:
                    async with checkpoint_saver(ddl=False, exclusive_thread_id=thread_id) as saver:
                        cp_tuple = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
                        async with tenant_session(tid, session_factory=session_factory) as session:
                            if not await lock_active_intake_fence(session, tid, idempotency_key, generation):
                                raise _IntakeFenceLost
                            current = (await session.execute(
                                select(exception_cases).where(
                                    exception_cases.c.tenant_id == tid,
                                    exception_cases.c.id == case_id,
                                ).with_for_update()
                            )).mappings().first()
                            if (
                                current is None or current["status"] != "INGESTING"
                                or current["checkpoint_version"] != intake_checkpoint_version
                                or current["workflow_thread_id"] != thread_id
                                or (current["ledger_json"] or {}).get("intake_owner") != owner
                            ):
                                raise _IntakeFenceLost
                            previous_erp_outcome = (await session.execute(
                                select(idempotency_records.c.outcome).where(
                                    idempotency_records.c.tenant_id == tid,
                                    idempotency_records.c.scope == "erp_resolution",
                                    idempotency_records.c.idempotency_key == f"case:{case_id}",
                                )
                            )).scalar_one_or_none()
                            needs_reconciliation = cp_tuple is not None or previous_erp_outcome is not None
                            update_case = update(exception_cases).where(
                                exception_cases.c.tenant_id == tid, exception_cases.c.id == case_id,
                            )
                            case_ledger = dict(current["ledger_json"] or {})
                            if needs_reconciliation:
                                case_ledger["erp_idempotency_key"] = f"case:{case_id}"
                                await session.execute(update_case.values(
                                    status="ESCALATED", pause_reason="RECOVERY_REQUIRED",
                                    ledger_json=case_ledger, updated_at=func.now(),
                                ))
                                await append_audit_event(
                                    session, tenant_id=tid, case_id=case_id, actor_sub=actor_sub,
                                    actor_role=actor_role, action="INTAKE_RECOVERY_REQUIRED",
                                    reason="Previous intake requires reconciliation",
                                    before_state={"status": "INGESTING"}, after_state={"status": "ESCALATED"},
                                    idempotency_key=idempotency_key,
                                )
                                await _complete_in_session(
                                    session, tid, "webhook_invoice", idempotency_key,
                                    hash_payload, generation, "UNKNOWN",
                                )
                            else:
                                case_ledger["intake_owner"] = {
                                    "idempotency_key": idempotency_key, "attempt_generation": generation,
                                }
                                await session.execute(update_case.values(
                                    ledger_json=case_ledger, updated_at=func.now(),
                                ))
                        if needs_reconciliation:
                            raise DomainError(
                                504, "WEBHOOK_OUTCOME_UNKNOWN", "Previous intake requires reconciliation",
                                {"case_id": str(case_id), "erp_idempotency_key": f"case:{case_id}"},
                            )
                except CheckpointWriterBusy as exc:
                    await release_intake_attempt()
                    raise DomainError(409, "CHECKPOINT_WRITER_BUSY", "Workflow is busy; retry shortly") from exc
                except _IntakeFenceLost as exc:
                    await release_intake_attempt()
                    raise DomainError(409, "INTAKE_FENCE_LOST", "Intake ownership changed; reconcile the current attempt") from exc
                duplicate_handled = True
            elif (
                existing_row is not None
                and existing_row["status"] == "POLICY_BLOCKED"
                and existing_row["pause_reason"] == "FINANCIAL_PRECISION_EXCEEDED"
                and existing_row["checkpoint_version"] == 1
                and origin is WebhookOrigin.BEARER
                and (
                    (action == "PROCEED_NEW" and generation == 1)
                    or (
                        action == "RETRY_AFTER_FAILURE"
                        and generation >= 2
                        and not reservation.get("reclaimed_stale")
                        and reservation["record"].get("response_json")
                        == pre_admission_busy_response(UUID(str(existing_row["id"])))
                    )
                )
            ):
                candidate_case_id = UUID(str(existing_row["id"]))
                candidate_thread_id = str(existing_row["workflow_thread_id"])
                proof = (existing_row.get("ledger_json") or {}).get("precision_rejection_evidence")
                link = proof.get("checkpoint_link") if isinstance(proof, dict) else None
                if (
                    isinstance(proof, dict)
                    and isinstance(link, dict)
                    and link.get("idempotency_key") != idempotency_key
                ):
                    try:
                        admitted_saver = await saver_locks.enter_async_context(
                            checkpoint_saver(ddl=False, exclusive_thread_id=candidate_thread_id)
                        )
                    except CheckpointWriterBusy as exc:
                        await saver_locks.aclose()
                        admitted_saver = None
                        await release_intake_attempt(
                            response=pre_admission_busy_response(candidate_case_id)
                        )
                        raise DomainError(409, "CHECKPOINT_WRITER_BUSY", "Workflow is busy; retry shortly") from exc
                    checkpoint_valid = False
                    async with LegacyERPClient(
                        settings.legacy_erp_base_url,
                        settings.legacy_erp_api_key,
                        transport=erp_transport or get_erp_transport(),
                    ) as erp:
                        graph = build_reconciliation_graph(
                            _build_graph_deps(
                                erp,
                                session_factory=session_factory,
                                scanner_available=scanner_available,
                            ),
                            checkpointer=admitted_saver,
                        )
                        checkpoint_valid = await validate_precision_rejection_checkpoint(
                            graph,
                            admitted_saver,
                            candidate_thread_id,
                            link,
                            tenant_id=tid,
                            case_id=candidate_case_id,
                            external_invoice_id=request.external_invoice_id,
                            origin=origin,
                        )
                    admitted = False
                    if checkpoint_valid:
                        try:
                            async with tenant_session(tid, session_factory=session_factory) as session:
                                admitted = await admit_precision_correction_in_session(
                                    session,
                                    tenant_id=tid,
                                    case_id=candidate_case_id,
                                    thread_id=candidate_thread_id,
                                    external_invoice_id=request.external_invoice_id,
                                    idempotency_key=idempotency_key,
                                    generation=generation,
                                    actor_sub=actor_sub,
                                    actor_role=actor_role,
                                    origin=origin,
                                    link=link,
                                    vendor_name=request.vendor_name,
                                    po_number=request.po_number,
                                    currency=request.currency,
                                    invoice_total=invoice_total_dec,
                                    policy_version=int(live_policy["version"]),
                                    synthetic_demo_data=synthetic_demo_data,
                                    llm_provider=settings.llm_provider,
                                )
                        except CorrectionFenceLostError as exc:
                            await saver_locks.aclose()
                            admitted_saver = None
                            await release_intake_attempt()
                            raise DomainError(
                                409, "INTAKE_FENCE_LOST",
                                "Intake ownership changed; reconcile the current attempt",
                            ) from exc
                    if admitted:
                        case_id = candidate_case_id
                        thread_id = candidate_thread_id
                        intake_checkpoint_version = 2
                        duplicate_handled = True
                    else:
                        await saver_locks.aclose()
                        admitted_saver = None
            if not duplicate_handled:
                await complete_idempotency_record(
                    tid,
                    "webhook_invoice",
                    idempotency_key,
                    hash_payload,
                    "FAILED",
                    attempt_generation=generation,
                    session_factory=session_factory,
                )
                raise DomainError(
                    409,
                    "DUPLICATE_INVOICE",
                    "Invoice already exists for tenant",
                    {
                        "external_invoice_id": request.external_invoice_id,
                        "existing_case_id": str(existing_row["id"])
                        if existing_row
                        else None,
                    },
                )

        line_meta: dict[str, dict[str, str | None]] = {}
        invoice_lines: list[dict[str, Any]] = []
        for item in request.line_items:
            meta = {"description": item.description, "unit": item.unit}
            line_meta[str(item.line_number)] = meta
            line_meta[item.sku] = meta
            invoice_lines.append(
                {
                    "line_number": item.line_number,
                    "sku": item.sku,
                    "quantity": item.quantity,
                    "unit_price": item.unit_price,
                }
            )

        email_input: dict[str, Any] = {}
        raw_email = request.dispute_email.model_dump() if request.dispute_email else None
        if raw_email is not None:
            email_input = {
                "message_id": raw_email["message_id"],
                "sender": raw_email["sender"],
                "subject": raw_email["subject"],
                "received_at": raw_email["received_at"],
                "body": raw_email["body_text"],
            }

        initial_state: ReconciliationState = {
            "tenant_id": str(tid),
            "tenant_short_code": str(tenant_info["short_code"]).lower(),
            "supplier_origin": origin.value,
            "case_id": str(case_id),
            "invoice": {
                "invoice_id": request.external_invoice_id,
                "po_number": request.po_number,
                "vendor_name": request.vendor_name,
                "vendor_code": request.vendor_code,
                "currency": request.currency,
                "total": request.invoice_total,
                "subtotal": request.subtotal,
                "tax_amount": request.tax_amount,
                "lines": invoice_lines,
            },
            "dispute_email": email_input,
            "checkpoint_version": intake_checkpoint_version,
            "intake_attempt": {
                "version": 1,
                "tenant_id": str(tid),
                "case_id": str(case_id),
                "invoice_id": request.external_invoice_id,
                "request_hash": compute_request_hash(hash_payload),
                "supplier_origin": origin.value,
                "idempotency_key": idempotency_key,
                "generation": generation,
                "case_version": intake_checkpoint_version,
            },
        }

        transport = erp_transport or get_erp_transport()
        completed_unknown_checkpoint_id: str | None = None
        precision_link: dict[str, Any] | None = None
        try:
            async with LegacyERPClient(
                settings.legacy_erp_base_url,
                settings.legacy_erp_api_key,
                transport=transport,
            ) as erp:
                deps = _build_graph_deps(
                    erp,
                    session_factory=session_factory,
                    scanner_available=scanner_available,
                    intake_fence=(idempotency_key, generation),
                    owner_case_id=str(case_id),
                )
                if admitted_saver is not None:
                    saver = admitted_saver
                else:
                    saver = await saver_locks.enter_async_context(
                        checkpoint_saver(ddl=False, exclusive_thread_id=thread_id)
                    )
                async with tenant_session(tid, session_factory=session_factory) as session:
                    if not await lock_active_intake_fence(session, tid, idempotency_key, generation):
                        raise _IntakeFenceLost
                    current = (await session.execute(select(exception_cases).where(
                        exception_cases.c.tenant_id == tid, exception_cases.c.id == case_id,
                        exception_cases.c.workflow_thread_id == thread_id,
                    ).with_for_update())).mappings().first()
                    if (current is None or current["status"] != "INGESTING"
                        or current["checkpoint_version"] != intake_checkpoint_version
                        or (current["ledger_json"] or {}).get("intake_owner") != {
                            "idempotency_key": idempotency_key, "attempt_generation": generation,
                        }):
                        raise _IntakeFenceLost
                graph = build_reconciliation_graph(deps, checkpointer=saver)
                result = await run_case_workflow(graph, initial_state)
                if result.get("rejection_outcome") == "erp_match_precision_v1":
                    precision_link = await _precision_checkpoint_link(graph, saver, thread_id, initial_state)
                    raise ERPMatchPrecisionError()
                checkpoint_id, interrupt_id = await _checkpoint_identity(graph, thread_id)
                if result.get("pause_reason") == "UNKNOWN_OUTCOME":
                    snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
                    if not snapshot.next and not snapshot.interrupts:
                        completed_unknown_checkpoint_id = snapshot.config["configurable"]["checkpoint_id"]
                erp_retry_count = sum(
                    1 for ev in erp.timeline_events if ev.detail != "success"
                )
        except _IntakeFenceLost as exc:
            await saver_locks.aclose()
            await release_intake_attempt()
            raise DomainError(409, "INTAKE_FENCE_LOST", "Intake ownership changed; reconcile the current attempt") from exc
        except CheckpointWriterBusy as exc:
            await saver_locks.aclose()
            await release_intake_attempt()
            raise DomainError(409, "CHECKPOINT_WRITER_BUSY", "Workflow is busy; retry shortly") from exc
        except Exception as exc:
            if not isinstance(exc, ERPMatchPrecisionError):
                await saver_locks.aclose()
            deterministic_precision = False
            async with tenant_session(tid, session_factory=session_factory) as session:
                if not await lock_active_intake_fence(session, tid, idempotency_key, generation):
                    raise DomainError(
                        409, "INTAKE_FENCE_LOST",
                        "Intake ownership changed; reconcile the current attempt",
                    ) from exc
                erp_row = (await session.execute(
                    select(idempotency_records.c.outcome).where(
                        idempotency_records.c.tenant_id == tid,
                        idempotency_records.c.scope == "erp_resolution",
                        idempotency_records.c.idempotency_key == f"case:{case_id}",
                    ).with_for_update()
                )).mappings().first()
                erp_outcome = str(erp_row["outcome"]) if erp_row is not None else None
                current = (await session.execute(
                    select(exception_cases).where(
                        exception_cases.c.tenant_id == tid,
                        exception_cases.c.id == case_id,
                    ).with_for_update()
                )).mappings().first()
                case_changed = (current is None or current["status"] != "INGESTING"
                    or current["external_invoice_id"] != request.external_invoice_id
                    or current["workflow_thread_id"] != thread_id
                    or current["checkpoint_version"] != intake_checkpoint_version
                    or (current["ledger_json"] or {}).get("intake_owner") != {
                        "idempotency_key": idempotency_key, "attempt_generation": generation,
                    })
                if case_changed:
                    await _complete_in_session(
                        session, tid, "webhook_invoice", idempotency_key, hash_payload,
                        generation, "UNKNOWN" if erp_outcome is not None else "FAILED",
                    )
                elif erp_outcome is not None:
                    await session.execute(
                        update(exception_cases).where(exception_cases.c.tenant_id == tid,
                                                      exception_cases.c.id == case_id)
                        .values(status="HITL_PAUSED", pause_reason="UNKNOWN_OUTCOME", updated_at=func.now())
                    )
                    await _complete_in_session(session, tid, "webhook_invoice", idempotency_key,
                                               hash_payload, generation, "UNKNOWN")
                elif isinstance(exc, DomainError):
                    assert current is not None
                    case_ledger = dict(current["ledger_json"] or {})
                    if isinstance(exc, ERPMatchPrecisionError) and precision_link is not None:
                        epoch = (await session.execute(
                            select(protocol_installation.c.epoch)
                        )).scalar_one_or_none()
                        original_birth = case_ledger.get("intake_birth")
                        expected_birth = {
                            "version": 1, "epoch": str(epoch), "tenant_id": str(tid),
                            "case_id": str(case_id), "invoice_id": request.external_invoice_id,
                            "idempotency_key": idempotency_key, "generation": generation,
                        }
                        if (epoch is not None and generation == 1 and original_birth == expected_birth
                                and not await recorded_erp_history_blocks_correction(
                                    session, tid, case_id, request.external_invoice_id,
                                )):
                            case_ledger["precision_rejection_evidence"] = {
                                "version": 1, "epoch": str(epoch), "checkpoint_link": precision_link,
                            }
                    await session.execute(
                        update(exception_cases).where(exception_cases.c.tenant_id == tid,
                                                      exception_cases.c.id == case_id)
                        .values(status="POLICY_BLOCKED", pause_reason=exc.error_code,
                                ledger_json=case_ledger, updated_at=func.now())
                    )
                    deterministic_precision = (
                        exc.status_code == 422
                        and exc.error_code == "FINANCIAL_PRECISION_EXCEEDED"
                        and erp_outcome is None
                    )
                    rejection_response: dict[str, Any] = {"deterministic_rejection": exc.error_code, "case_id": str(case_id)}
                    if isinstance(exc, ERPMatchPrecisionError):
                        rejection_response.update({
                            "rejection_source": "erp_match_precision_v1",
                            "supplier_origin": origin.value,
                        })
                        if precision_link is not None:
                            rejection_response["checkpoint_link"] = precision_link
                    await _complete_in_session(
                        session, tid, "webhook_invoice", idempotency_key, hash_payload, generation,
                        "ACCEPTED" if deterministic_precision else "FAILED",
                        response=rejection_response if deterministic_precision else None,
                    )
                    if deterministic_precision:
                        await append_audit_event(
                            session, tenant_id=tid, case_id=case_id,
                            actor_sub=actor_sub, actor_role=actor_role,
                            action="INTAKE_VALIDATION_REJECTED", reason=exc.error_code,
                            before_state={"status": "INGESTING"}, after_state={"status": "POLICY_BLOCKED"},
                            idempotency_key=idempotency_key,
                            checkpoint_ref=precision_link["checkpoint_id"] if precision_link else None,
                        )
                else:
                    await _complete_in_session(session, tid, "webhook_invoice", idempotency_key,
                                               hash_payload, generation, "FAILED")
            if case_changed:
                raise DomainError(
                    409, "INTAKE_FENCE_LOST",
                    "Intake ownership changed; reconcile the current attempt",
                ) from exc
            if erp_outcome is not None:
                logging.getLogger(__name__).warning(
                    "Ingestion failed after ERP activity (%s) correlation_id=%s",
                    type(exc).__name__, get_correlation_id(),
                )
                raise DomainError(
                    504, "ERP_OUTCOME_UNKNOWN",
                    "Workflow failed after ERP write-back began; reconcile before retrying",
                    {"idempotency_key": idempotency_key, "erp_idempotency_key": f"case:{case_id}",
                     "case_id": str(case_id)},
                ) from exc
            if isinstance(exc, DomainError):
                if deterministic_precision:
                    raise DomainError(exc.status_code, exc.error_code, exc.message,
                                      {"case_id": str(case_id)}) from exc
                raise
            logging.getLogger(__name__).warning(
                "Ingestion failed (%s) correlation_id=%s", type(exc).__name__, get_correlation_id()
            )
            if isinstance(exc, ERPRetryExhaustedError):
                raise DomainError(502, "ERP_UNAVAILABLE", "Legacy ERP is unavailable") from exc
            raise DomainError(502, "WORKFLOW_EXECUTION_FAILED", "Workflow execution failed") from exc

        status = str(result["status"])
        pause_reason = result.get("pause_reason")
        if (status == "HITL_PAUSED" and pause_reason not in ("UNKNOWN_OUTCOME", "RECONCILE_UNKNOWN")
                and not (checkpoint_id and interrupt_id)):
            status, pause_reason = "ESCALATED", "WORKFLOW_NOT_RESUMABLE"
        policy_version = int(result["policy_version"])
        match_data = dict(result["match"])
        citations = list(result.get("citations") or [])
        ledger_lines = _project_ledger_lines(match_data, line_meta, citations)
        variance_basis = _variance_basis(match_data)
        llm_proposal = result.get("llm_proposal")
        erp_posting_id = result.get("erp_posting_id")
        ledger_json = {
            "lines": ledger_lines,
            "match": match_data,
            "variance_basis": variance_basis,
            "currency_error": result.get("currency_error"),
            "llm_proposal": llm_proposal,
            "provider_input_scan": (result.get("scan") or {}).get("provider_input"),
            "supplier_evidence_verified": result.get("supplier_evidence_verified") is True,
            "supplier_mismatch": result.get("supplier_mismatch") is True,
            "supplier_origin": result.get("supplier_origin"),
            "erp_posting_id": erp_posting_id,
            "checkpoint_id": checkpoint_id,
            "interrupt_id": interrupt_id,
        }
        email_json = _project_email(raw_email, result)
        timeline_json = _project_timeline(
            list(result.get("timeline_events") or []),
            provider=settings.llm_provider,
            thread_id=thread_id,
            status=status,
            pause_reason=pause_reason,
            policy_version=policy_version,
            pending_interrupt=bool(checkpoint_id and interrupt_id),
        )
        now = datetime.now(UTC)
        sla_deadline = _compute_sla(status, now)
        detector_reason = (result.get("scan") or {}).get("detector_reason") or None

        response: dict[str, Any] = {
            "case_id": str(case_id), "status": status, "idempotency_outcome": "ACCEPTED",
            "idempotency_key": idempotency_key, "workflow_thread_id": thread_id,
            "tenant_id": str(tid), "tenant_short_code": tenant_info["short_code"], "actor_role": actor_role,
        }
        post_error = _workflow_outcome_error(
            pause_reason, idempotency_key=idempotency_key,
            erp_key=str(result.get("idempotency_key") or f"case:{case_id}"), case_id=case_id,
            policy_version=policy_version, checkpoint_version=intake_checkpoint_version, status=status,
        )
        completion_outcome = ("ACCEPTED" if post_error is None else
                              "UNKNOWN" if post_error.error_code == "ERP_OUTCOME_UNKNOWN" else
                              "ACCEPTED" if pause_reason == "POLICY_CHANGED" and status == "ESCALATED" else "FAILED")
        if pause_reason == "POLICY_CHANGED" and status == "ESCALATED":
            response.update(deterministic_rejection="POLICY_CHANGED", policy_version=policy_version,
                            checkpoint_version=intake_checkpoint_version)
        async with tenant_session(tid, session_factory=session_factory) as session:
            if not await lock_active_intake_fence(session, tid, idempotency_key, generation):
                raise DomainError(409, "INTAKE_FENCE_LOST", "Intake ownership changed; reconcile the current attempt")
            projected = await session.execute(
                update(exception_cases)
                .where(
                    exception_cases.c.tenant_id == tid,
                    exception_cases.c.id == case_id,
                    exception_cases.c.status == "INGESTING",
                    exception_cases.c.checkpoint_version == intake_checkpoint_version,
                )
                .values(
                    matched_payable_total=Decimal(str(match_data["matched_payable_total"])),
                    variance_amount=Decimal(str(match_data["variance_amount"])),
                    variance_pct=(
                        Decimal(str(match_data["variance_pct"]))
                        if match_data.get("variance_pct") is not None
                        else None
                    ),
                    status=status,
                    pause_reason=pause_reason,
                    policy_version=policy_version,
                    checkpoint_version=intake_checkpoint_version,
                    injection_status=str(result["injection_status"]),
                    detector_reason=detector_reason,
                    required_approvals=int(result["required_approvals"]),
                    approvals_json=list(result.get("approvals_received") or []),
                    ledger_json=ledger_json,
                    citations_json=citations,
                    email_json=email_json,
                    timeline_json=timeline_json,
                    sla_deadline_at=sla_deadline,
                    updated_at=now,
                )
                .returning(exception_cases.c.id)
            )
            if projected.first() is None:
                raise DomainError(
                    409, "INTAKE_FENCE_LOST",
                    "Intake ownership changed; reconcile the current attempt",
                )
            audit_row = await append_audit_event(
                session,
                tenant_id=tid,
                case_id=case_id,
                actor_sub=actor_sub,
                actor_role=actor_role,
                action=f"CASE_{status}",
                reason=pause_reason or f"Workflow transitioned to {status}",
                before_state={"status": "INGESTING"},
                after_state={
                    "status": status,
                    "pause_reason": pause_reason,
                    "invoice_total": str(match_data["invoice_total"]),
                    "variance_amount": str(match_data["variance_amount"]),
                    "injection_status": str(result["injection_status"]),
                },
                policy_version=policy_version,
                checkpoint_ref=thread_id,
                idempotency_key=idempotency_key,
                erp_posting_id=erp_posting_id,
            )
            stored_response = response if completion_outcome == "ACCEPTED" else None
            if (completion_outcome == "UNKNOWN" and completed_unknown_checkpoint_id
                    and result.get("idempotency_key") == f"case:{case_id}"):
                recovery_link: dict[str, Any] = {
                    "case_id": str(case_id), "checkpoint_id": completed_unknown_checkpoint_id,
                    "erp_generation": result["idempotency_attempt_generation"],
                }
                if intake_checkpoint_version != 1:
                    recovery_link["case_version"] = intake_checkpoint_version
                stored_response = {"case_id": str(case_id), "recovery_link": recovery_link}
            await _complete_in_session(
                session, tid, "webhook_invoice", idempotency_key, hash_payload, generation,
                completion_outcome, response=stored_response, posting=erp_posting_id,
            )
    finally:
        await saver_locks.aclose()

    if post_error is not None:
        raise post_error

    return IngestOutcome(
        response=response,
        audit_event_id=str(audit_row["event_id"]),
        erp_retry_count=erp_retry_count,
    )


async def list_cases(
    principal: Principal,
    *,
    statuses: list[str] | None = None,
    min_variance: str | None = None,
    max_variance: str | None = None,
    currency: str | None = None,
    sla_filter: str = "all",
    injection_only: bool = False,
    sort: str = "sla_asc",
    page: int = 1,
    page_size: int = 20,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    """List tenant-scoped cases with strict validation and RLS enforcement."""
    if not 1 <= page <= 200 or not 1 <= page_size <= 50:
        raise DomainError(
            422, "INVALID_PAGINATION", "page must be between 1 and 200 and page_size between 1 and 50"
        )
    if statuses:
        bad = [s for s in statuses if s not in _VALID_STATUSES]
        if bad:
            raise DomainError(422, "INVALID_STATUS_FILTER", f"Invalid status: {bad[0]}")
    if sla_filter not in _VALID_SLA_FILTERS:
        raise DomainError(422, "INVALID_SLA_FILTER", "Invalid sla_filter value")
    if sort not in _VALID_SORTS:
        raise DomainError(422, "INVALID_SORT", "Invalid sort value")
    if currency is not None and (
        len(currency) != 3 or not currency.isascii() or not currency.isalpha() or not currency.isupper()
    ):
        raise DomainError(422, "INVALID_CURRENCY", "Currency must be 3 uppercase letters")

    if currency is None and (min_variance is not None or max_variance is not None or sort == "variance_desc"):
        raise DomainError(422, "CURRENCY_REQUIRED", "Currency is required for variance comparison")

    min_dec: Decimal | None = None
    max_dec: Decimal | None = None
    try:
        if min_variance is not None:
            min_dec = Decimal(_decimal_string(min_variance))
            if min_dec < 0:
                raise ValueError("min_variance must be nonnegative")
        if max_variance is not None:
            max_dec = Decimal(_decimal_string(max_variance))
            if max_dec < 0:
                raise ValueError("max_variance must be nonnegative")
        if min_dec is not None and max_dec is not None and min_dec > max_dec:
            raise ValueError("min_variance cannot exceed max_variance")
    except ValueError as exc:
        raise DomainError(422, "INVALID_VARIANCE_FILTER", str(exc)) from exc

    tenant_info = await resolve_tenant_info(
        principal.tenant_id, session_factory=session_factory
    )
    now = datetime.now(UTC)

    filters: list[Any] = [exception_cases.c.status != "INGESTING"]
    if statuses:
        filters.append(exception_cases.c.status.in_(statuses))
    if min_dec is not None:
        filters.append(func.abs(exception_cases.c.variance_amount) >= min_dec)
    if max_dec is not None:
        filters.append(func.abs(exception_cases.c.variance_amount) <= max_dec)
    if currency is not None:
        filters.append(exception_cases.c.currency == currency)
    if sla_filter == "overdue":
        filters.append(
            exception_cases.c.sla_deadline_at.is_not(None),
        )
        filters.append(exception_cases.c.sla_deadline_at < now)
    elif sla_filter == "due_soon":
        filters.append(exception_cases.c.sla_deadline_at.is_not(None))
        filters.append(exception_cases.c.sla_deadline_at >= now)
        filters.append(exception_cases.c.sla_deadline_at <= now + timedelta(hours=6))
    if injection_only:
        filters.append(exception_cases.c.injection_status != "CLEAN")

    order: tuple[Any, ...]
    if sort == "variance_desc":
        order = (
            desc(func.abs(exception_cases.c.variance_amount)).nulls_last(),
            asc(exception_cases.c.id),
        )
    elif sort == "updated_desc":
        order = (desc(exception_cases.c.updated_at), asc(exception_cases.c.id))
    else:
        order = (
            asc(exception_cases.c.sla_deadline_at).nulls_last(),
            asc(exception_cases.c.created_at),
            asc(exception_cases.c.id),
        )

    async with tenant_session(
        principal.tenant_id, session_factory=session_factory
    ) as session:
        live_policy_version = int(
            (
                await session.execute(
                    select(tenant_policies.c.version).where(
                        tenant_policies.c.tenant_id == principal.tenant_id
                    )
                )
            ).scalar_one()
        )
        total = int(
            (
                await session.execute(
                    select(func.count()).select_from(exception_cases).where(*filters)
                )
            ).scalar_one()
        )
        rows = (
            (
                await session.execute(
                    select(exception_cases)
                    .where(*filters)
                    .order_by(*order)
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .mappings()
            .all()
        )

    caps, _ = _clean_capabilities(principal.role)
    return {
        "tenant": tenant_info,
        "tenant_id": str(principal.tenant_id),
        "tenant_short_code": tenant_info["short_code"],
        "actor_role": principal.role.value,
        "items": [
            _summarize_case(dict(row), live_policy_version=live_policy_version)
            for row in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
        "capabilities": caps,
    }


async def get_case_detail(
    principal: Principal,
    case_id: UUID,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    """Return full evidence, citations, timeline, and actor capabilities for one case."""
    tenant_info = await resolve_tenant_info(
        principal.tenant_id, session_factory=session_factory
    )
    async with tenant_session(
        principal.tenant_id, session_factory=session_factory
    ) as session:
        live_policy_version = int(
            (
                await session.execute(
                    select(tenant_policies.c.version).where(
                        tenant_policies.c.tenant_id == principal.tenant_id
                    )
                )
            ).scalar_one()
        )
        row = (
            (
                await session.execute(
                    select(exception_cases).where(
                        exception_cases.c.id == case_id,
                        exception_cases.c.status != "INGESTING",
                    )
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise DomainError(404, "CASE_NOT_FOUND", "Case not found")
    case_dict = dict(row)
    summary = _summarize_case(case_dict, live_policy_version=live_policy_version)
    ledger_json = case_dict.get("ledger_json") or {}
    caps, locks = _clean_capabilities(
        principal.role,
        case_status=summary["status"],
        injection_status=summary["injection_status"],
        pause_reason=summary["pause_reason"],
        supplier_evidence_verified=trusted_supplier_evidence(ledger_json),
        actor_sub=principal.sub,
        approvals_received=summary["approvals_received"],
    )
    return {
        "tenant_id": str(principal.tenant_id),
        "tenant_short_code": tenant_info["short_code"],
        "actor_role": principal.role.value,
        "case_summary": summary,
        "ledger_lines": list(ledger_json.get("lines") or []),
        "provider_input_scan": ledger_json.get("provider_input_scan"),
        "contract_citations": list(case_dict.get("citations_json") or []),
        "dispute_email": case_dict.get("email_json"),
        "timeline_events": list(case_dict.get("timeline_json") or []),
        "allowed_actions": caps,
        "lock_reasons": locks,
    }


async def _fail_decision_idempotency(
    tenant_id: UUID,
    scope: str,
    idempotency_key: str,
    payload: dict[str, Any],
    generation: int,
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> None:
    await complete_idempotency_record(
        tenant_id,
        scope,
        idempotency_key,
        payload,
        "FAILED",
        attempt_generation=generation,
        session_factory=session_factory,
    )


@asynccontextmanager
async def _case_decision_fence(
    tenant_id: UUID,
    case_id: UUID,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> AsyncIterator[tuple[dict[str, Any], dict[str, Any] | None, int]]:
    """Serialize case decisions locally and cross-process without holding DB connections across I/O."""
    fence_payload = {"case_id": str(case_id), "tenant_id": str(tenant_id)}
    async with _case_lock(tenant_id, case_id):
        fence_generation: int | None = None
        policy_row: dict[str, Any] | None = None
        case_raw: dict[str, Any] | None = None
        for attempt in range(4):
            async with tenant_session(
                tenant_id, session_factory=session_factory
            ) as session:
                fence_res = await reserve_idempotency_key_in_session(
                    session,
                    tenant_id,
                    "case_fence",
                    str(case_id),
                    fence_payload,
                    stale_after_seconds=_STALE_IN_FLIGHT_SECONDS,
                )
                if fence_res["action"] in ("PROCEED_NEW", "RETRY_AFTER_FAILURE"):
                    fence_generation = int(fence_res["attempt_generation"])
                    policy_row = dict(
                        (
                            await session.execute(
                                select(tenant_policies).where(
                                    tenant_policies.c.tenant_id == tenant_id
                                )
                            )
                        )
                        .mappings()
                        .one()
                    )
                    raw = (
                        (
                            await session.execute(
                                select(exception_cases).where(
                                    exception_cases.c.id == case_id,
                                    exception_cases.c.status != "INGESTING",
                                )
                            )
                        )
                        .mappings()
                        .first()
                    )
                    case_raw = dict(raw) if raw is not None else None
                    break
            if attempt < 3:
                await asyncio.sleep(0.05)
        if fence_generation is None or policy_row is None:
            raise DomainError(
                409,
                "CASE_DECISION_IN_PROGRESS",
                "Another decision is currently in progress for this case; retry shortly",
            )
        try:
            yield policy_row, case_raw, fence_generation
        finally:
            try:
                await complete_idempotency_record(
                    tenant_id,
                    "case_fence",
                    str(case_id),
                    fence_payload,
                    "FAILED",
                    attempt_generation=fence_generation,
                    session_factory=session_factory,
                )
            except (RuntimeError, SQLAlchemyError):
                logging.getLogger(__name__).warning(
                    "Failed to release case_fence correlation_id=%s",
                    get_correlation_id(),
                )


async def _recover_accepted_approval(
    principal: Principal, case_id: UUID, key: str, request: CaseDecisionRequest,
    original: dict[str, Any], tenant_short_code: str,
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> dict[str, Any] | None:
    tid = principal.tenant_id
    scope = f"decision:{case_id}"
    erp_key = f"case:{case_id}"
    thread_id = make_thread_id(tid, case_id)
    link = (original.get("response_json") or {}).get("approval_dispatch")
    if (not isinstance(link, dict) or link.get("thread_id") != thread_id
            or link.get("erp_key") != erp_key
            or link.get("case_version") != request.expected_checkpoint_version
            or type(link.get("erp_generation")) is not int
            or not isinstance(link.get("erp_request_hash"), str)):
        return None
    generation = int(original["attempt_generation"])
    intent_match = (
        idempotency_records.c.tenant_id == tid,
        idempotency_records.c.scope == "erp_resolution",
        idempotency_records.c.idempotency_key == erp_key,
        idempotency_records.c.request_hash == link["erp_request_hash"],
        idempotency_records.c.attempt_generation == link["erp_generation"],
        idempotency_records.c.outcome == "ACCEPTED",
    )
    try:
        async with (
            _case_decision_fence(tid, case_id, session_factory=session_factory) as (_, _, fence),
            checkpoint_saver(ddl=False, exclusive_thread_id=thread_id) as saver,
        ):
            settings = get_settings()
            async with LegacyERPClient(settings.legacy_erp_base_url, settings.legacy_erp_api_key) as erp:
                graph = build_reconciliation_graph(_build_graph_deps(erp), checkpointer=saver)
                latest = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
                if latest is None:
                    return None
                snapshot = await graph.aget_state(latest.config)
            state = snapshot.values
            completed_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
            human = state.get("human_decision") or {}
            origin = human.get("approval_origin") or {}
            provider = origin.get("timeline_provider")
            posting = state.get("erp_posting_id")
            approvals = state.get("approvals_received")
            if (
                not isinstance(completed_id, str) or completed_id != latest.checkpoint["id"]
                or snapshot.next or snapshot.interrupts or provider not in ("mock", "azure")
                or state.get("tenant_id") != str(tid) or state.get("case_id") != str(case_id)
                or state.get("status") != "APPROVED_POSTED"
                or human.get("decision") != "APPROVE_POST" or human.get("actor_sub") != principal.sub
                or state.get("policy_version") != request.expected_policy_version
                or origin.get("request_key") != key or origin.get("request_hash") != original["request_hash"]
                or origin.get("generation") != generation
                or not origin.get("checkpoint_id") or not origin.get("interrupt_id")
                or completed_id == origin["checkpoint_id"]
                or state.get("idempotency_key") != erp_key
                or state.get("idempotency_attempt_generation") != link["erp_generation"]
                or not isinstance(posting, str) or not posting or not isinstance(approvals, list)
                or type(state.get("required_approvals")) is not int
            ):
                return None
            async with tenant_session(tid, session_factory=session_factory) as session:
                if not await lock_active_case_fence(session, tid, str(case_id), fence):
                    return None
                current = (await session.execute(select(idempotency_records).where(
                    idempotency_records.c.tenant_id == tid, idempotency_records.c.id == original["id"],
                    idempotency_records.c.scope == scope, idempotency_records.c.idempotency_key == key,
                    idempotency_records.c.request_hash == original["request_hash"],
                    idempotency_records.c.attempt_generation == generation,
                ).with_for_update())).mappings().first()
                if current is None:
                    return None
                if current["outcome"] == "ACCEPTED":
                    stored = current["response_json"] or {}
                    if stored.get("case_id") != str(case_id) or stored.get("erp_posting_id") != posting:
                        return None
                    return {**stored, "decision_outcome": "REPLAY_IGNORED", "idempotency_outcome": "REPLAY_IGNORED"}
                if current["outcome"] != "IN_FLIGHT" or current["response_json"] != original["response_json"]:
                    return None
                confirmed = (await session.execute(select(idempotency_records.c.id).where(
                    *intent_match, idempotency_records.c.erp_posting_id == posting,
                ).with_for_update())).scalar_one_or_none()
                if confirmed is None:
                    return None
                case = (await session.execute(select(exception_cases).where(
                    exception_cases.c.tenant_id == tid, exception_cases.c.id == case_id,
                    exception_cases.c.workflow_thread_id == thread_id,
                    exception_cases.c.status == "HITL_PAUSED",
                    exception_cases.c.checkpoint_version == link["case_version"],
                ).with_for_update())).mappings().first()
                if case is None or case["pause_reason"] == "UNKNOWN_OUTCOME":
                    return None
                ledger = dict(case["ledger_json"] or {})
                if any(ledger.get(field) != origin[field] for field in ("checkpoint_id", "interrupt_id")):
                    return None
                ledger.update(checkpoint_id=None, interrupt_id=None, erp_posting_id=posting)
                new_version = case["checkpoint_version"] + 1
                policy_version = state["policy_version"]
                pause_reason = state.get("pause_reason")
                timeline = _project_timeline(
                    state.get("timeline_events") or [], provider=provider,
                    thread_id=thread_id, status="APPROVED_POSTED", pause_reason=pause_reason,
                    policy_version=policy_version,
                )
                await session.execute(update(exception_cases).where(exception_cases.c.id == case_id).values(
                    status="APPROVED_POSTED", pause_reason=pause_reason, checkpoint_version=new_version,
                    policy_version=policy_version, ledger_json=ledger, timeline_json=timeline,
                    approvals_json=approvals, required_approvals=state["required_approvals"],
                    sla_deadline_at=None, updated_at=func.now(),
                ))
                audit = await append_audit_event(
                    session, tenant_id=tid, case_id=case_id, actor_sub=principal.sub,
                    actor_role=principal.role.value, action="DECISION_APPROVE_POST",
                    reason=request.note,
                    before_state={"status": "HITL_PAUSED", "checkpoint_version": case["checkpoint_version"],
                                  "policy_version": case["policy_version"]},
                    after_state={"status": "APPROVED_POSTED", "checkpoint_version": new_version,
                                 "policy_version": policy_version, "pause_reason": pause_reason,
                                 "approvals_count": len(approvals)},
                    policy_version=policy_version, checkpoint_ref=thread_id, idempotency_key=key,
                    erp_posting_id=posting,
                )
                response = {
                    "tenant_id": str(tid), "tenant_short_code": tenant_short_code,
                    "actor_role": principal.role.value, "case_id": str(case_id), "status": "APPROVED_POSTED",
                    "decision_outcome": "POSTED_TO_ERP", "idempotency_outcome": "ACCEPTED",
                    "idempotency_key": key, "erp_posting_id": posting, "approvals_received": approvals,
                    "required_approvals": state["required_approvals"], "audit_event_id": str(audit["event_id"]),
                }
                await session.execute(update(idempotency_records).where(
                    idempotency_records.c.id == current["id"]
                ).values(outcome="ACCEPTED", erp_posting_id=posting, response_json=response, updated_at=func.now()))
                return response
    except CheckpointWriterBusy:
        return None
    except DomainError as exc:
        if exc.error_code != "CASE_DECISION_IN_PROGRESS":
            raise
        return None


async def submit_case_decision(
    principal: Principal,
    case_id: UUID,
    *,
    idempotency_key: str,
    request: CaseDecisionRequest,
    erp_transport: httpx.AsyncBaseTransport | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    """Validate RBAC, concurrency, and idempotency; resume HITL or escalate BLOCKED cases."""
    validate_idempotency_key(idempotency_key)
    tenant_info = await resolve_tenant_info(
        principal.tenant_id, session_factory=session_factory
    )

    if request.decision == "ESCALATE":
        if principal.role == Role.AUDITOR:
            raise DomainError(
                403, "CAPABILITY_DENIED", "Read-only auditor cannot mutate"
            )
    elif principal.role != Role.FINANCE_APPROVER:
        raise DomainError(
            403, "CAPABILITY_DENIED", "Requires role: finance_approver"
        )

    async with tenant_session(
        principal.tenant_id, session_factory=session_factory
    ) as session:
        invoice_id = (
            await session.execute(
                select(exception_cases.c.external_invoice_id).where(
                    exception_cases.c.id == case_id,
                    exception_cases.c.status != "INGESTING",
                )
            )
        ).scalar_one_or_none()
    if invoice_id is None:
        raise DomainError(404, "CASE_NOT_FOUND", "Case not found")

    scope = f"decision:{case_id}"
    hash_payload = {
        "tenant_id": str(principal.tenant_id),
        "case_id": str(case_id),
        "actor_sub": principal.sub,
        "actor_role": principal.role.value,
        **request.model_dump(),
    }
    reservation = await reserve_idempotency_key(
        principal.tenant_id,
        scope,
        idempotency_key,
        hash_payload,
        session_factory=session_factory,
    )
    action = reservation["action"]
    if action == "RECONCILE_UNKNOWN":
        if request.decision == "APPROVE_POST":
            original = reservation["record"]
            recovered = await _recover_late_erp_receipt(
                principal.tenant_id, str(tenant_info["short_code"]), invoice_id, idempotency_key,
                original, actor_sub=principal.sub, actor_role=principal.role.value,
                erp_transport=erp_transport, session_factory=session_factory,
            )
            if recovered is not None:
                return recovered[0]
            accepted = await _accepted_after_recovery(principal.tenant_id, original, session_factory)
            if accepted is not None:
                reservation["record"] = accepted
                action = "REPLAY_RETURN_EXISTING"
        if action == "RECONCILE_UNKNOWN":
            raise DomainError(
                504, "ERP_OUTCOME_UNKNOWN",
                "Previous decision ended with unknown ERP outcome; reconcile before retrying",
                {"idempotency_key": idempotency_key, "erp_idempotency_key": f"case:{case_id}",
                 "case_id": str(case_id)},
            )
    if action == "REPLAY_RETURN_EXISTING":
        stored = dict(reservation["record"].get("response_json") or {})
        if stored.get("deterministic_rejection") == "POLICY_CHANGED":
            raise _policy_deferral_error(
                case_id, stored["policy_version"], stored["checkpoint_version"],
            )
        return {
            **stored,
            "tenant_id": str(principal.tenant_id),
            "tenant_short_code": tenant_info["short_code"],
            "actor_role": principal.role.value,
            "decision_outcome": "REPLAY_IGNORED",
            "idempotency_outcome": "REPLAY_IGNORED",
        }
    if action == "CONFLICT_PAYLOAD_MISMATCH":
        raise DomainError(
            409,
            "IDEMPOTENCY_PAYLOAD_MISMATCH",
            "Idempotency key reused with a different decision payload",
        )
    if action == "CONFLICT_IN_FLIGHT":
        if request.decision == "APPROVE_POST":
            settled = await _recover_accepted_approval(
                principal, case_id, idempotency_key, request, reservation["record"],
                str(tenant_info["short_code"]), session_factory,
            )
            if settled is not None:
                return settled
        raise DomainError(
            409,
            "IDEMPOTENCY_IN_FLIGHT",
            "Decision with this idempotency key is already in flight",
        )

    generation = int(reservation["attempt_generation"])

    async def fail_and_raise(err: DomainError) -> None:
        await _fail_decision_idempotency(
            principal.tenant_id,
            scope,
            idempotency_key,
            hash_payload,
            generation,
            session_factory,
        )
        raise err

    try:
        fence_cm = _case_decision_fence(
            principal.tenant_id, case_id, session_factory=session_factory
        )
        fence_entered = False
        policy_row, case_raw, fence_generation = await fence_cm.__aenter__()
        fence_entered = True
    except DomainError as exc:
        await fail_and_raise(exc)
        raise  # pragma: no cover

    try:
        if case_raw is None:
            await fail_and_raise(DomainError(404, "CASE_NOT_FOUND", "Case not found"))
        case_row = dict(cast(Any, case_raw))
        status = str(case_row["status"])
        pause_reason = _case_pause_reason(case_row)
        live_policy_ver = int(policy_row["version"])
        row_policy_ver = int(case_row["policy_version"])
        effective_policy_ver = (
            live_policy_ver if status == "HITL_PAUSED" else row_policy_ver
        )
        checkpoint_ver = int(case_row["checkpoint_version"])

        if status == "HITL_PAUSED" and pause_reason == "UNKNOWN_OUTCOME" and request.decision != "ESCALATE":
            await fail_and_raise(
                DomainError(
                    504,
                    "ERP_OUTCOME_UNKNOWN",
                    "Case has an unreconciled ERP write-back; reconcile before retrying",
                    {
                        "idempotency_key": idempotency_key,
                        "erp_idempotency_key": f"case:{case_id}",
                        "case_id": str(case_id),
                    },
                )
            )
        if (
            status == "HITL_PAUSED" and request.decision != "ESCALATE"
            and case_row["injection_status"] == "CLEAN"
            and not trusted_supplier_evidence(case_row.get("ledger_json") or {})
        ):
            supplier_error_code = (
                "SUPPLIER_MISMATCH"
                if pause_reason == "SUPPLIER_MISMATCH"
                else "SUPPLIER_IDENTITY_UNVERIFIED"
            )
            await fail_and_raise(
                DomainError(403, supplier_error_code, "Supplier identity requires reconciliation")
            )
        if request.decision != "ESCALATE" and (
            status == "POLICY_BLOCKED" or case_row["injection_status"] != "CLEAN"
        ):
            await fail_and_raise(
                DomainError(
                    403,
                    "POLICY_BLOCKED",
                    "Financial decisions are blocked for quarantined or policy-blocked cases",
                )
            )
        if request.decision == "ESCALATE":
            if status not in ("HITL_PAUSED", "POLICY_BLOCKED"):
                await fail_and_raise(
                    DomainError(
                        409,
                        "INVALID_CASE_STATE",
                        f"Case in status {status} cannot be escalated",
                    )
                )
        elif status != "HITL_PAUSED":
            await fail_and_raise(
                DomainError(
                    409,
                    "INVALID_CASE_STATE",
                    f"Case in status {status} is not awaiting a financial decision",
                )
            )

        if (
            request.expected_checkpoint_version != checkpoint_ver
            or request.expected_policy_version != effective_policy_ver
        ):
            await fail_and_raise(
                DomainError(
                    409,
                    "STALE_CASE_CONFLICT",
                    "Case checkpoint or policy version is stale; refresh and review again",
                    {
                        "current_checkpoint_version": checkpoint_ver,
                        "current_policy_version": effective_policy_ver,
                    },
                )
            )

        ledger_json = dict(case_row.get("ledger_json") or {})
        prior_approvals = (
            list(case_row.get("approvals_json") or [])
            if row_policy_ver == live_policy_ver
            else []
        )

        # Direct audited service transition for POLICY_BLOCKED or UNKNOWN_OUTCOME escalation (ended graph).
        if request.decision == "ESCALATE" and (
            status == "POLICY_BLOCKED" or pause_reason == "UNKNOWN_OUTCOME"
        ):
            now = datetime.now(UTC)
            new_checkpoint = checkpoint_ver + 1
            async with tenant_session(
                principal.tenant_id, session_factory=session_factory
            ) as session:
                if not await lock_active_case_fence(session, principal.tenant_id, str(case_id), fence_generation):
                    raise DomainError(409, "CASE_FENCE_LOST", "Case decision ownership changed; refresh and reconcile")
                current = (await session.execute(
                    select(
                        exception_cases.c.timeline_json,
                        exception_cases.c.pause_reason,
                    ).where(
                        exception_cases.c.tenant_id == principal.tenant_id,
                        exception_cases.c.id == case_id,
                        exception_cases.c.checkpoint_version == checkpoint_ver,
                        exception_cases.c.status == status,
                    ).with_for_update()
                )).first()
                if current is None:
                    raise DomainError(
                        409,
                        "STALE_CASE_CONFLICT",
                        "Case changed concurrently; refresh and retry",
                        {
                            "current_checkpoint_version": checkpoint_ver + 1,
                            "current_policy_version": effective_policy_ver,
                        },
                    )
                timeline = list(current.timeline_json or [])
                escalated_pause_reason = _escalation_pause_reason(
                    current.pause_reason, timeline,
                )
                timeline.append(build_timeline_event(
                    cursor_seq=len(timeline) + 1, node_name="human_escalation",
                    state="completed", duration_ms=0, verdict="ESCALATED",
                    reason=request.note, trace_id=str(case_row["workflow_thread_id"]),
                ))
                await session.execute(
                    update(exception_cases).where(exception_cases.c.id == case_id)
                    .values(
                        status="ESCALATED", pause_reason=escalated_pause_reason,
                        checkpoint_version=new_checkpoint, timeline_json=timeline,
                        sla_deadline_at=None, updated_at=now,
                    )
                )
                audit_row = await append_audit_event(
                    session,
                    tenant_id=principal.tenant_id,
                    case_id=case_id,
                    actor_sub=principal.sub,
                    actor_role=principal.role.value,
                    action="CASE_ESCALATED",
                    reason=request.note,
                    before_state={
                        "status": status,
                        "pause_reason": pause_reason,
                        "checkpoint_version": checkpoint_ver,
                    },
                    after_state={
                        "status": "ESCALATED",
                        "pause_reason": escalated_pause_reason,
                        "checkpoint_version": new_checkpoint,
                        "escalation_target": request.escalation_target,
                    },
                    policy_version=row_policy_ver,
                    checkpoint_ref=str(case_row["workflow_thread_id"]),
                    idempotency_key=idempotency_key,
                )
                resp = {
                    "tenant_id": str(principal.tenant_id),
                    "tenant_short_code": tenant_info["short_code"],
                    "actor_role": principal.role.value,
                    "case_id": str(case_id),
                    "status": "ESCALATED",
                    "decision_outcome": "ESCALATED",
                    "idempotency_outcome": "ACCEPTED",
                    "idempotency_key": idempotency_key,
                    "erp_posting_id": None,
                    "approvals_received": list(case_row.get("approvals_json") or []),
                    "required_approvals": int(case_row["required_approvals"]),
                    "audit_event_id": str(audit_row["event_id"]),
                }
                await _complete_in_session(session, principal.tenant_id, scope, idempotency_key, hash_payload, generation, "ACCEPTED", response=resp)
            return resp

        # Pre-validate decision against live policy before resuming LangGraph interrupt().
        if request.decision != "ESCALATE":
            if any(item.get("actor_sub") == principal.sub for item in prior_approvals):
                await fail_and_raise(DomainError(403, "DUPLICATE_APPROVER", "Approver already approved this case"))
            match_dict = dict(ledger_json["match"])
            match_obj = _build_match_object(match_dict)
            live_cfg = TenantPolicyConfig(
                version=live_policy_ver,
                auto_approve_max_amount=policy_row["auto_approve_max_amount"],
                auto_approve_max_pct=policy_row["auto_approve_max_pct"],
                threshold_combination_mode=policy_row["threshold_combination_mode"],
                dual_approval_threshold_amount=policy_row["dual_approval_threshold_amount"],
                inclusive_bounds=bool(policy_row["inclusive_bounds"]),
                required_approvals_high_value=int(policy_row["required_approvals_high_value"]),
                eligible_approver_roles=tuple(policy_row["eligible_approver_roles"]),
            )
            if principal.role.value not in live_cfg.eligible_approver_roles:
                await fail_and_raise(
                    DomainError(
                        403,
                        "CAPABILITY_DENIED",
                        "Approver role is not eligible under current tenant policy",
                    )
                )
            email_json = case_row.get("email_json") or {}
            scan_obj = InjectionScanResult(
                InjectionStatus(case_row["injection_status"]),
                [],
                list(email_json.get("redacted_spans") or []),
                str(email_json.get("full_plain_text_redacted") or ""),
                str(email_json.get("full_plain_text_redacted") or ""),
                "",
                str(email_json.get("scanned_at") or ""),
            )
            live_eval = evaluate_policy(
                match_obj,
                live_cfg,
                scan_obj,
                currency_error=ledger_json.get("currency_error"),
            )
            if live_eval.status == "POLICY_BLOCKED":
                await fail_and_raise(
                    DomainError(
                        403,
                        "POLICY_BLOCKED",
                        live_eval.pause_reason or "Case is blocked under current policy",
                    )
                )
            records = [ApprovalIntentRecord(**item) for item in prior_approvals]
            graph_checkpoint_ver = (
                int(prior_approvals[0].get("checkpoint_version", 1))
                if prior_approvals
                else 1
            )
            try:
                validate_human_decision(
                    request.decision,
                    case_status="HITL_PAUSED",
                    scan_status=str(case_row["injection_status"]),
                    actor_sub=principal.sub,
                    prior_approvals=records,
                    case_id=str(case_id),
                    checkpoint_version=graph_checkpoint_ver,
                    policy_version=live_policy_ver,
                    currency=str(case_row["currency"]),
                    required_approvals=max(1, live_eval.required_approvals),
                    invoice_total=match_dict["invoice_total"],
                    eligible_payable_amount=match_dict["matched_payable_total"],
                    short_pay_amount=request.short_pay_amount,
                    credit_memo_amount=request.credit_memo_amount,
                    currency_error=ledger_json.get("currency_error"),
                )
            except DuplicateApproverError as exc:
                await fail_and_raise(DomainError(403, "DUPLICATE_APPROVER", str(exc)))
            except PermissionError as exc:
                await fail_and_raise(DomainError(403, "POLICY_BLOCKED", str(exc)))
            except (ValueError, TypeError, ArithmeticError) as exc:
                await fail_and_raise(DomainError(422, "INVALID_DECISION", str(exc)))

        decision_payload: dict[str, Any] = {
            "decision": request.decision,
            "actor_sub": principal.sub,
            "actor_role": principal.role.value,
            "note": request.note,
            "expected_policy_version": request.expected_policy_version,
        }
        if request.short_pay_amount is not None:
            decision_payload["short_pay_amount"] = request.short_pay_amount
        if request.credit_memo_amount is not None:
            decision_payload["credit_memo_amount"] = request.credit_memo_amount
        if request.escalation_target is not None:
            decision_payload["escalation_target"] = request.escalation_target

        settings = get_settings()
        transport = erp_transport or get_erp_transport()
        completed_unknown_checkpoint_id: str | None = None
        approval_dispatch = (
            ApprovalDispatch(
                key=idempotency_key, request_hash=compute_request_hash(hash_payload),
                generation=generation, case_version=checkpoint_ver,
                thread_id=str(case_row["workflow_thread_id"]),
            )
            if request.decision == "APPROVE_POST" else None
        )
        try:
            async with LegacyERPClient(
                settings.legacy_erp_base_url,
                settings.legacy_erp_api_key,
                transport=transport,
            ) as erp:
                deps = _build_graph_deps(
                    erp, session_factory=session_factory,
                    case_fence=(str(case_id), fence_generation),
                    approval=approval_dispatch,
                    owner_case_id=str(case_id),
                )
                async with checkpoint_saver(
                    ddl=False, exclusive_thread_id=str(case_row["workflow_thread_id"])
                ) as saver:
                    async with tenant_session(
                        principal.tenant_id, session_factory=session_factory
                    ) as session:
                        if not await lock_active_case_fence(
                            session, principal.tenant_id, str(case_id), fence_generation
                        ):
                            raise _CaseFenceLost
                    graph = build_reconciliation_graph(deps, checkpointer=saver)
                    live_checkpoint_id, live_interrupt_id = await _checkpoint_identity(
                        graph, str(case_row["workflow_thread_id"])
                    )
                    if (not live_checkpoint_id or not live_interrupt_id
                            or ledger_json.get("checkpoint_id") != live_checkpoint_id
                            or ledger_json.get("interrupt_id") != live_interrupt_id):
                        raise _StaleCheckpointError
                    if approval_dispatch is not None:
                        decision_payload["approval_origin"] = {
                            "request_key": approval_dispatch.key,
                            "request_hash": approval_dispatch.request_hash,
                            "generation": approval_dispatch.generation,
                            "checkpoint_id": live_checkpoint_id,
                            "interrupt_id": live_interrupt_id,
                            "timeline_provider": settings.llm_provider,
                        }
                    result = await resume_case_workflow(
                        graph, principal.tenant_id, case_id, decision_payload,
                        checkpoint_id=live_checkpoint_id, interrupt_id=live_interrupt_id,
                    )
                    checkpoint_id, interrupt_id = await _checkpoint_identity(
                        graph, str(case_row["workflow_thread_id"])
                    )
                    if request.decision == "APPROVE_POST" and result.get("pause_reason") == "UNKNOWN_OUTCOME":
                        snapshot = await graph.aget_state({
                            "configurable": {"thread_id": str(case_row["workflow_thread_id"])}
                        })
                        if not snapshot.next and not snapshot.interrupts:
                            completed_unknown_checkpoint_id = snapshot.config["configurable"]["checkpoint_id"]
        except CheckpointWriterBusy:
            await fail_and_raise(DomainError(
                409, "CHECKPOINT_WRITER_BUSY", "Workflow is busy; retry shortly"
            ))
        except _CaseFenceLost:
            await fail_and_raise(DomainError(
                409, "CASE_FENCE_LOST", "Case decision ownership changed; refresh and reconcile"
            ))
        except _StaleCheckpointError:
            await fail_and_raise(DomainError(
                409, "STALE_CASE_CONFLICT", "Workflow checkpoint changed; refresh and reconcile"
            ))
        except Exception as exc:
            erp_outcome: str | None = None
            async with tenant_session(
                principal.tenant_id, session_factory=session_factory
            ) as session:
                erp_row = (
                    (
                        await session.execute(
                            select(idempotency_records.c.outcome).where(
                                idempotency_records.c.tenant_id == principal.tenant_id,
                                idempotency_records.c.scope == "erp_resolution",
                                idempotency_records.c.idempotency_key
                                == f"case:{case_id}",
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                if erp_row is not None:
                    erp_outcome = str(erp_row["outcome"])
            if erp_outcome in ("IN_FLIGHT", "ACCEPTED", "UNKNOWN"):
                logging.getLogger(__name__).warning(
                    "Workflow resume failed after ERP activity (%s) correlation_id=%s",
                    type(exc).__name__, get_correlation_id(),
                )
                async with tenant_session(principal.tenant_id, session_factory=session_factory) as session:
                    if await lock_active_case_fence(session, principal.tenant_id, str(case_id), fence_generation):
                        timeline = list(case_row.get("timeline_json") or [])
                        timeline.append({
                            **build_timeline_event(
                                cursor_seq=len(timeline) + 1,
                                node_name="erp_post",
                                state="failed",
                                attempt=1,
                                duration_ms=0,
                                verdict="UNKNOWN_OUTCOME",
                                reason="ERP outcome requires reconciliation",
                                provider="deterministic",
                                trace_id=str(case_row["workflow_thread_id"]),
                            ),
                            "duration_ms": 0,
                        })
                        projected = await session.execute(
                            update(exception_cases).where(
                                exception_cases.c.tenant_id == principal.tenant_id,
                                exception_cases.c.id == case_id,
                                exception_cases.c.checkpoint_version == checkpoint_ver,
                            ).values(
                                status="HITL_PAUSED", pause_reason="UNKNOWN_OUTCOME",
                                checkpoint_version=checkpoint_ver + 1,
                                timeline_json=timeline, updated_at=func.now(),
                            ).returning(exception_cases.c.id)
                        )
                        if projected.first() is not None:
                            await append_audit_event(
                                session, tenant_id=principal.tenant_id, case_id=case_id,
                                actor_sub=principal.sub, actor_role=principal.role.value,
                                action="ERP_OUTCOME_UNKNOWN", reason="ERP outcome requires reconciliation",
                                before_state={"status": status, "checkpoint_version": checkpoint_ver},
                                after_state={"status": "HITL_PAUSED", "pause_reason": "UNKNOWN_OUTCOME",
                                             "checkpoint_version": checkpoint_ver + 1},
                                policy_version=row_policy_ver,
                                checkpoint_ref=str(case_row["workflow_thread_id"]),
                                idempotency_key=idempotency_key,
                            )
                    await _complete_in_session(
                        session, principal.tenant_id, scope, idempotency_key,
                        hash_payload, generation, "UNKNOWN",
                    )
                raise DomainError(
                    504,
                    "ERP_OUTCOME_UNKNOWN",
                    "ERP resolution write-back failed with unknown outcome; reconcile before retrying",
                    {
                        "idempotency_key": idempotency_key,
                        "erp_idempotency_key": f"case:{case_id}",
                        "case_id": str(case_id),
                    },
                ) from exc
            logging.getLogger(__name__).warning(
                "Workflow resume failed (%s) correlation_id=%s", type(exc).__name__, get_correlation_id()
            )
            await fail_and_raise(
                DomainError(
                    502,
                    "WORKFLOW_RESUME_FAILED",
                    "Workflow resume failed",
                )
            )

        if "__interrupt__" in result:
            interrupts = result["__interrupt__"]
            first_val = (
                getattr(interrupts[0], "value", None) if interrupts else None
            )
            if isinstance(first_val, dict) and (
                first_val.get("stale_policy_conflict") or first_val.get("validation_error")
            ):
                if not checkpoint_id or not interrupt_id:
                    await fail_and_raise(DomainError(409, "STALE_CASE_CONFLICT", "Workflow pause requires reconciliation"))
                ledger_json["checkpoint_id"] = checkpoint_id
                ledger_json["interrupt_id"] = interrupt_id
                async with tenant_session(principal.tenant_id, session_factory=session_factory) as session:
                    if not await lock_active_case_fence(session, principal.tenant_id, str(case_id), fence_generation):
                        raise DomainError(409, "STALE_CASE_CONFLICT", "Workflow pause requires reconciliation")
                    projected = await session.execute(
                        update(exception_cases).where(
                            exception_cases.c.tenant_id == principal.tenant_id,
                            exception_cases.c.id == case_id,
                            exception_cases.c.checkpoint_version == checkpoint_ver,
                        ).values(ledger_json=ledger_json, checkpoint_version=checkpoint_ver + 1,
                                 updated_at=func.now()).returning(exception_cases.c.id)
                    )
                    if projected.first() is None:
                        raise DomainError(409, "STALE_CASE_CONFLICT", "Workflow pause requires reconciliation")
                    await _complete_in_session(session, principal.tenant_id, scope, idempotency_key,
                                               hash_payload, generation, "FAILED")
                if first_val.get("stale_policy_conflict"):
                    raise DomainError(409, "STALE_CASE_CONFLICT", "Policy changed; refresh and review again", {"current_checkpoint_version": checkpoint_ver + 1, "current_policy_version": first_val["current_policy_version"]})
                msg = str(first_val["validation_error"])
                if "already approved" in msg.lower():
                    raise DomainError(403, "DUPLICATE_APPROVER", msg)
                raise DomainError(422, "INVALID_DECISION", msg)

        new_status = str(result["status"])
        new_pause_reason = result.get("pause_reason")
        new_policy_ver = int(result["policy_version"])
        new_checkpoint_ver = checkpoint_ver + 1
        new_approvals = list(result.get("approvals_received") or [])
        new_required = int(result["required_approvals"])
        erp_posting_id = result.get("erp_posting_id")
        ledger_json["checkpoint_id"] = checkpoint_id
        ledger_json["interrupt_id"] = interrupt_id
        if erp_posting_id:
            ledger_json["erp_posting_id"] = erp_posting_id
        timeline_json = _project_timeline(
            list(result.get("timeline_events") or []),
            provider=settings.llm_provider,
            thread_id=str(case_row["workflow_thread_id"]),
            status=new_status,
            pause_reason=new_pause_reason,
            policy_version=new_policy_ver,
            pending_interrupt=bool(checkpoint_id and interrupt_id),
        )
        now = datetime.now(UTC)
        post_error = _workflow_outcome_error(
            new_pause_reason, idempotency_key=idempotency_key,
            erp_key=str(result.get("idempotency_key") or f"case:{case_id}"), case_id=case_id,
            policy_version=new_policy_ver, checkpoint_version=new_checkpoint_ver, status=new_status,
        )
        if post_error is None and new_status in ("APPROVED_POSTED", "RESOLVED_SHORT_PAY", "RESOLVED_CREDIT_MEMO", "AUTO_APPROVED") and (not isinstance(erp_posting_id, str) or not erp_posting_id):
            post_error = DomainError(
                504,
                "ERP_OUTCOME_UNKNOWN",
                "ERP acknowledgement requires reconciliation",
                {
                    "idempotency_key": idempotency_key,
                    "erp_idempotency_key": result.get("idempotency_key")
                    or f"case:{case_id}",
                    "case_id": str(case_id),
                },
            )
            new_status, new_pause_reason = "HITL_PAUSED", "UNKNOWN_OUTCOME"
        elif post_error is None and new_status == "HITL_PAUSED" and not (checkpoint_id and interrupt_id):
            post_error = DomainError(409, "WORKFLOW_NOT_RESUMABLE", "Workflow did not pause for approval")
            new_status, new_pause_reason = "ESCALATED", "WORKFLOW_NOT_RESUMABLE"
        elif post_error is None and new_status not in ("ESCALATED", "HITL_PAUSED", "RESOLVED_CREDIT_MEMO", "APPROVED_POSTED", "RESOLVED_SHORT_PAY", "AUTO_APPROVED"):
            post_error = DomainError(502, "WORKFLOW_INVALID_STATE", "Workflow returned an invalid state")
            new_status, new_pause_reason = "ESCALATED", "WORKFLOW_INVALID_STATE"
        decision_outcome = {"ESCALATED": "ESCALATED", "HITL_PAUSED": "AWAITING_SECOND_APPROVER", "RESOLVED_CREDIT_MEMO": "CREDIT_MEMO_REQUESTED"}.get(new_status, "POSTED_TO_ERP")

        async with tenant_session(
            principal.tenant_id, session_factory=session_factory
        ) as session:
            if not await lock_active_case_fence(session, principal.tenant_id, str(case_id), fence_generation):
                raise DomainError(409, "CASE_FENCE_LOST", "Case decision ownership changed; refresh and reconcile")
            updated_result = await session.execute(
                update(exception_cases)
                .where(
                    exception_cases.c.id == case_id,
                    exception_cases.c.checkpoint_version == checkpoint_ver,
                )
                .values(
                    status=new_status,
                    pause_reason=new_pause_reason,
                    policy_version=new_policy_ver,
                    checkpoint_version=new_checkpoint_ver,
                    required_approvals=new_required,
                    approvals_json=new_approvals,
                    ledger_json=ledger_json,
                    timeline_json=timeline_json,
                    sla_deadline_at=_compute_sla(new_status, now),
                    updated_at=now,
                )
                .returning(exception_cases.c.id)
            )
            if updated_result.first() is None:
                raise DomainError(409, "STALE_CASE_CONFLICT", "Case changed concurrently; refresh and retry")
            audit_row = await append_audit_event(
                session,
                tenant_id=principal.tenant_id,
                case_id=case_id,
                actor_sub=principal.sub,
                actor_role=principal.role.value,
                action=(
                    "ERP_OUTCOME_UNKNOWN"
                    if new_pause_reason == "UNKNOWN_OUTCOME"
                    else f"DECISION_{request.decision}"
                ),
                reason=request.note,
                before_state={
                    "status": status,
                    "checkpoint_version": checkpoint_ver,
                    "policy_version": row_policy_ver,
                },
                after_state={
                    "status": new_status,
                    "pause_reason": new_pause_reason,
                    "checkpoint_version": new_checkpoint_ver,
                    "policy_version": new_policy_ver,
                    "approvals_count": len(new_approvals),
                },
                policy_version=new_policy_ver,
                checkpoint_ref=str(case_row["workflow_thread_id"]),
                idempotency_key=idempotency_key,
                erp_posting_id=erp_posting_id,
            )
            resp = {
                "tenant_id": str(principal.tenant_id), "tenant_short_code": tenant_info["short_code"],
                "actor_role": principal.role.value, "case_id": str(case_id), "status": new_status,
                "decision_outcome": decision_outcome, "idempotency_outcome": "ACCEPTED",
                "idempotency_key": idempotency_key, "erp_posting_id": erp_posting_id,
                "approvals_received": new_approvals, "required_approvals": new_required,
                "audit_event_id": str(audit_row["event_id"]),
            }
            response: dict[str, Any] | None
            if new_pause_reason == "POLICY_CHANGED" and new_status == "ESCALATED":
                completion = "ACCEPTED"
                response = {
                    "case_id": str(case_id), "deterministic_rejection": "POLICY_CHANGED",
                    "policy_version": new_policy_ver, "checkpoint_version": new_checkpoint_ver,
                }
            else:
                completion = (
                    "ACCEPTED" if post_error is None else
                    "UNKNOWN" if post_error.error_code == "ERP_OUTCOME_UNKNOWN" else "FAILED"
                )
                response = resp if post_error is None else None
                if (completion == "UNKNOWN" and completed_unknown_checkpoint_id
                        and result.get("idempotency_key") == f"case:{case_id}"):
                    response = {"case_id": str(case_id), "recovery_link": {
                        "case_id": str(case_id), "checkpoint_id": completed_unknown_checkpoint_id,
                        "case_version": new_checkpoint_ver,
                        "erp_generation": result["idempotency_attempt_generation"],
                    }}
            await _complete_in_session(session, principal.tenant_id, scope, idempotency_key, hash_payload,
                generation, completion, response=response, posting=erp_posting_id)

        if post_error is not None:
            raise post_error
        return resp
    finally:
        if fence_entered:
            await fence_cm.__aexit__(None, None, None)


def _public_audit_idempotency_record(item: Mapping[str, Any]) -> dict[str, Any]:
    record = _row_dict(item)
    resp = record.get("response_json")
    if isinstance(resp, dict) and "pre_admission_retry" in resp:
        record["response_json"] = None
    return record


async def get_case_audit(
    principal: Principal,
    case_id: UUID,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    """Return RLS-scoped append-only audit trail and idempotency records for a case."""
    tenant_info = await resolve_tenant_info(
        principal.tenant_id, session_factory=session_factory
    )
    async with tenant_session(
        principal.tenant_id, session_factory=session_factory
    ) as session:
        case_row = (
            await session.execute(
                select(exception_cases.c.id).where(
                    exception_cases.c.id == case_id,
                    exception_cases.c.status != "INGESTING",
                )
            )
        ).scalar_one_or_none()
        if case_row is None:
            raise DomainError(404, "CASE_NOT_FOUND", "Case not found")
        events = await list_audit_events(
            session, tenant_id=principal.tenant_id, case_id=case_id
        )
        idem_rows = (
            (
                await session.execute(
                    select(
                        idempotency_records.c.id,
                        idempotency_records.c.tenant_id,
                        idempotency_records.c.scope,
                        idempotency_records.c.idempotency_key,
                        idempotency_records.c.request_hash,
                        idempotency_records.c.outcome,
                        idempotency_records.c.attempt_generation,
                        idempotency_records.c.erp_posting_id,
                        idempotency_records.c.response_json,
                        idempotency_records.c.created_at,
                        idempotency_records.c.updated_at,
                    )
                    .where(
                        idempotency_records.c.tenant_id == principal.tenant_id,
                        or_(
                            idempotency_records.c.scope == f"decision:{case_id}",
                            (idempotency_records.c.scope == "erp_resolution")
                            & (idempotency_records.c.idempotency_key == f"case:{case_id}"),
                            (idempotency_records.c.scope == "webhook_invoice")
                            & (
                                idempotency_records.c.response_json["case_id"].astext
                                == str(case_id)
                            ),
                        ),
                    )
                    .order_by(asc(idempotency_records.c.created_at))
                )
            )
            .mappings()
            .all()
        )
    return {
        "tenant_id": str(principal.tenant_id),
        "tenant_short_code": tenant_info["short_code"],
        "actor_role": principal.role.value,
        "audit_events": events,
        "idempotency_records": [
            _public_audit_idempotency_record(dict(item)) for item in idem_rows
        ],
    }
