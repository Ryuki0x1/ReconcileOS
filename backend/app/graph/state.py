"""Graph state and injectable boundaries. Checkpoints contain only primitive values."""

from dataclasses import dataclass, field
from typing import Any, Protocol, TypedDict
from uuid import UUID

from app.db.idempotency_store import (
    authorize_erp_dispatch,
    complete_idempotency_record,
    find_accepted_erp_intent,
    reconcile_unknown_record,
    reserve_erp_intent,
)


def make_thread_id(tenant_id: UUID | str, case_id: UUID | str) -> str:
    return f"tenant:{UUID(str(tenant_id))}:case:{UUID(str(case_id))}"


class ERPAdapter(Protocol):
    # Adapters may additionally provide async get_posting_receipt(tenant, invoice, key).
    # Without it, unknown outcomes remain unresolved.
    async def get_purchase_order(self, po_number: str) -> dict[str, Any]: ...
    async def get_goods_receipt(self, po_number: str) -> dict[str, Any]: ...
    async def post_resolution(
        self, invoice_id: str, idempotency_key: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...


class ClauseRetriever(Protocol):
    async def retrieve_clauses(
        self,
        tenant_id: str,
        *,
        query_text: str,
        vendor_name: str | None = None,
        top_k: int = 5,
    ) -> list[dict[str, Any]]: ...


class ProposalGenerator(Protocol):
    async def propose_resolution(self, *, case_context: dict[str, Any]) -> Any: ...


class IdempotencyAdapter(Protocol):
    async def find_accepted(
        self, tenant_id: str, key: str, payload: dict[str, Any],
    ) -> dict[str, Any] | None: ...
    async def reserve(
        self, tenant_id: str, scope: str, key: str, payload: dict[str, Any],
        *, expected_policy_version: int,
    ) -> dict[str, Any]: ...
    async def authorize_dispatch(
        self, tenant_id: str, scope: str, key: str, payload: dict[str, Any],
        *, attempt_generation: int,
    ) -> bool: ...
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
    ) -> dict[str, Any]: ...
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
    ) -> dict[str, Any]: ...


class DatabaseIdempotency:
    find_accepted = staticmethod(find_accepted_erp_intent)
    reserve = staticmethod(reserve_erp_intent)
    authorize_dispatch = staticmethod(authorize_erp_dispatch)
    complete = staticmethod(complete_idempotency_record)
    reconcile_unknown = staticmethod(reconcile_unknown_record)


class PolicyProvider(Protocol):
    async def __call__(self, tenant_id: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class GraphDependencies:
    erp: ERPAdapter
    retriever: ClauseRetriever
    llm: ProposalGenerator
    policy_loader: PolicyProvider
    idempotency: IdempotencyAdapter = field(default_factory=DatabaseIdempotency)
    scanner_available: bool = True


class ReconciliationState(TypedDict, total=False):
    tenant_id: str
    tenant_short_code: str
    case_id: str
    invoice: dict[str, Any]
    dispute_email: dict[str, Any]
    scan: dict[str, Any]
    injection_status: str
    match: dict[str, Any]
    currency_error: str | None
    supplier_evidence_verified: bool
    supplier_origin: str
    supplier_mismatch: bool
    citations: list[dict[str, Any]]
    llm_proposal: dict[str, Any]
    policy: dict[str, Any]
    policy_evaluation: dict[str, Any]
    policy_version: int
    checkpoint_version: int
    intake_attempt: dict[str, Any]
    rejection_outcome: str | None
    status: str
    pause_reason: str | None
    required_approvals: int
    approvals_received: list[dict[str, Any]]
    human_decision: dict[str, Any] | None
    idempotency_key: str
    idempotency_action: str
    idempotency_attempt_generation: int
    erp_posting_id: str | None
    timeline_events: list[dict[str, Any]]
