"""Validated HTTP contracts for cases, webhook ingestion, and the demo simulator."""

import re
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, StrictBool, StrictInt, StrictStr

from app.api.schemas import StrictModel


def _decimal_string(value: str) -> str:
    """Validate a finite decimal string without JSON floats or whitespace."""
    if not re.fullmatch(
        r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value
    ):
        raise ValueError("must be a finite decimal string")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("must be a finite decimal string") from exc
    if not number.is_finite():
        raise ValueError("must be a finite decimal string")
    return value


def _money_string(value: str) -> str:
    value = _decimal_string(value)
    number = Decimal(value)
    exponent = number.as_tuple().exponent
    if not isinstance(exponent, int) or exponent < -4 or abs(number) >= Decimal(100000000000000):
        raise ValueError("must fit Numeric(18,4)")
    return value


DecimalString = Annotated[StrictStr, AfterValidator(_decimal_string)]
MoneyString = Annotated[StrictStr, AfterValidator(_money_string)]
NonEmpty = Annotated[StrictStr, Field(min_length=1)]
Currency = Annotated[StrictStr, Field(pattern=r"^[A-Z]{3}$")]
CaseStatus = Literal[
    "HITL_PAUSED",
    "AUTO_APPROVED",
    "APPROVED_POSTED",
    "POLICY_BLOCKED",
    "ESCALATED",
    "RESOLVED_SHORT_PAY",
    "RESOLVED_CREDIT_MEMO",
]
InjectionStatusLiteral = Literal["CLEAN", "QUARANTINED", "SCAN_UNAVAILABLE"]
ScenarioId = Literal[
    "clean_3way_auto_approve",
    "contract_tier_price_variance",
    "partial_delivery_short_pay",
    "duplicate_webhook_replay",
    "flaky_erp_503_schema_drift",
    "prompt_injection_dispute_email",
]


class InvoiceLineItemInput(StrictModel):
    line_number: StrictInt = Field(ge=1)
    sku: NonEmpty
    quantity: MoneyString
    unit_price: MoneyString
    description: StrictStr | None = None
    unit: StrictStr | None = None


class DisputeEmailInput(StrictModel):
    message_id: NonEmpty
    sender: NonEmpty
    subject: StrictStr
    received_at: NonEmpty
    body_text: StrictStr


class WebhookInvoiceRequest(StrictModel):
    vendor_code: NonEmpty | None = None
    external_event_id: NonEmpty
    external_invoice_id: NonEmpty
    vendor_name: NonEmpty
    po_number: NonEmpty | None = None
    currency: Currency
    invoice_total: MoneyString
    subtotal: MoneyString
    tax_amount: MoneyString
    line_items: list[InvoiceLineItemInput] = Field(min_length=1)
    dispute_email: DisputeEmailInput | None = None
    schema_version: Literal["v1", "v2"]


class TenantInfo(StrictModel):
    id: NonEmpty
    slug: NonEmpty
    short_code: NonEmpty
    name: NonEmpty


class CapabilitySet(StrictModel):
    read_evidence: StrictBool
    read_audit: StrictBool
    escalate: StrictBool
    approve_post: StrictBool
    short_pay: StrictBool
    request_credit_memo: StrictBool
    edit_tenant_policy: StrictBool
    reveal_redacted_span: StrictBool
    run_simulator: StrictBool
    run_evals: StrictBool
    read_scorecard: StrictBool


class ApprovalRecordResponse(StrictModel):
    actor_sub: NonEmpty
    case_id: NonEmpty
    checkpoint_version: StrictInt = Field(ge=1)
    policy_version: StrictInt = Field(ge=1)
    decision: NonEmpty
    currency: Currency
    payable_amount: DecimalString | None = None
    credit_memo_amount: MoneyString | None = None


class CaseSummaryResponse(StrictModel):
    id: NonEmpty
    external_invoice_id: NonEmpty
    vendor_name: NonEmpty
    po_number: StrictStr | None
    currency: Currency
    invoice_total: MoneyString
    matched_payable_total: DecimalString | None
    variance_amount: DecimalString | None
    variance_pct: DecimalString | None
    variance_basis: StrictStr
    status: CaseStatus
    pause_reason: StrictStr | None
    policy_version: StrictInt = Field(ge=1)
    evaluated_policy_version: StrictInt = Field(ge=1)
    checkpoint_version: StrictInt = Field(ge=1)
    sla_deadline_at: StrictStr | None
    approvals_received: list[ApprovalRecordResponse]
    required_approvals: StrictInt = Field(ge=0)
    injection_status: InjectionStatusLiteral
    erp_posting_id: StrictStr | None
    synthetic_demo_data: StrictBool
    llm_provider: Literal["mock", "azure"]
    llm_proposal: dict[str, Any] | None = None
    created_at: StrictStr
    updated_at: StrictStr


class LedgerLineResponse(StrictModel):
    line_id: NonEmpty
    sku: StrictStr
    description: StrictStr | None
    unit: StrictStr | None
    invoice_qty: DecimalString
    invoice_unit_price: DecimalString
    invoice_amount: DecimalString
    po_qty: DecimalString | None
    po_unit_price: DecimalString | None
    po_amount: DecimalString | None
    receipt_qty: DecimalString | None
    receipt_amount: DecimalString | None
    unit_price_pct_delta: DecimalString | None
    amount_delta: DecimalString | None
    received_qty_delta: DecimalString | None
    evidence_status: Literal["MATCHED", "VARIANCE", "MISSING_EVIDENCE", "NOT_APPLICABLE"]
    verdict: StrictStr
    linked_clause_id: StrictStr | None


class ContractCitationResponse(StrictModel):
    contract_title: NonEmpty
    contract_version: NonEmpty
    tenant_id: NonEmpty
    vendor_name: StrictStr | None = None
    section: NonEmpty
    clause_id: NonEmpty
    page_number: StrictInt = Field(ge=1)
    char_start: StrictInt = Field(ge=0)
    char_end: StrictInt = Field(ge=0)
    quoted_span: StrictStr
    similarity_score: DecimalString
    retrieved_at: StrictStr


class DisputeEmailResponse(StrictModel):
    message_id: NonEmpty
    sender: NonEmpty
    received_at: StrictStr
    subject: StrictStr
    untrusted_label: Literal["Untrusted vendor text"]
    injection_status: InjectionStatusLiteral
    detector_reason: StrictStr | None
    scanned_at: StrictStr | None
    sanitized_excerpt: StrictStr
    full_plain_text_redacted: StrictStr
    raw_span_reveal_allowed: StrictBool
    redacted_spans: list[StrictStr] = Field(default_factory=list)


class TimelineEventResponse(StrictModel):
    cursor_seq: StrictInt = Field(ge=1)
    node_name: StrictStr
    state: StrictStr
    attempt: StrictInt = Field(ge=1)
    started_at: StrictStr
    duration_ms: StrictInt = Field(ge=0)
    verdict: StrictStr
    reason: StrictStr
    provider: StrictStr
    trace_id: StrictStr | None
    trace_url: StrictStr | None
    interrupt_payload: dict[str, Any] | None = None
    erp_attempts: list[dict[str, Any]] | None = None


class WebhookInvoiceResponse(StrictModel):
    case_id: NonEmpty
    status: CaseStatus
    idempotency_outcome: Literal["ACCEPTED", "REPLAY_IGNORED"]
    idempotency_key: NonEmpty
    workflow_thread_id: NonEmpty
    tenant_id: NonEmpty
    tenant_short_code: NonEmpty
    actor_role: NonEmpty


class CaseListResponse(StrictModel):
    tenant: TenantInfo
    tenant_id: NonEmpty
    tenant_short_code: NonEmpty
    actor_role: NonEmpty
    items: list[CaseSummaryResponse]
    total: StrictInt = Field(ge=0)
    page: StrictInt = Field(ge=1)
    page_size: StrictInt = Field(ge=1, le=50)
    capabilities: CapabilitySet


class ProviderInputScanResponse(StrictModel):
    phase: Literal["provider_context", "provider_message"]
    reasons: list[StrictStr]


class CaseDetailResponse(StrictModel):
    tenant_id: NonEmpty
    tenant_short_code: NonEmpty
    actor_role: NonEmpty
    case_summary: CaseSummaryResponse
    ledger_lines: list[LedgerLineResponse]
    provider_input_scan: ProviderInputScanResponse | None = None
    contract_citations: list[ContractCitationResponse]
    dispute_email: DisputeEmailResponse | None
    timeline_events: list[TimelineEventResponse]
    allowed_actions: CapabilitySet
    lock_reasons: dict[str, StrictStr]


class CaseDecisionRequest(StrictModel):
    decision: Literal["APPROVE_POST", "SHORT_PAY", "REQUEST_CREDIT_MEMO", "ESCALATE"]
    note: StrictStr = Field(min_length=3)
    expected_checkpoint_version: StrictInt = Field(ge=1)
    expected_policy_version: StrictInt = Field(ge=1)
    short_pay_amount: MoneyString | None = None
    credit_memo_amount: MoneyString | None = None
    escalation_target: StrictStr | None = None


class CaseDecisionResponse(StrictModel):
    tenant_id: NonEmpty
    tenant_short_code: NonEmpty
    actor_role: NonEmpty
    case_id: NonEmpty
    status: CaseStatus
    decision_outcome: Literal[
        "POSTED_TO_ERP",
        "AWAITING_SECOND_APPROVER",
        "CREDIT_MEMO_REQUESTED",
        "ESCALATED",
        "REPLAY_IGNORED",
    ]
    idempotency_outcome: Literal["ACCEPTED", "REPLAY_IGNORED"]
    idempotency_key: NonEmpty
    erp_posting_id: StrictStr | None
    approvals_received: list[ApprovalRecordResponse]
    required_approvals: StrictInt = Field(ge=0)
    audit_event_id: NonEmpty


class AuditEventResponse(StrictModel):
    seq_id: StrictInt
    event_id: NonEmpty
    tenant_id: NonEmpty
    case_id: StrictStr | None
    actor_sub: NonEmpty
    actor_role: NonEmpty
    action: NonEmpty
    reason: StrictStr
    before_state: dict[str, Any] | None
    after_state: dict[str, Any] | None
    policy_version: StrictInt | None
    checkpoint_ref: StrictStr | None
    idempotency_key: StrictStr | None
    erp_posting_id: StrictStr | None
    prev_hash: NonEmpty
    event_hash: NonEmpty
    created_at: StrictStr


class IdempotencyRecordResponse(StrictModel):
    id: NonEmpty
    tenant_id: NonEmpty
    scope: NonEmpty
    idempotency_key: NonEmpty
    request_hash: NonEmpty
    outcome: Literal["IN_FLIGHT", "ACCEPTED", "REPLAY_IGNORED", "FAILED", "UNKNOWN"]
    attempt_generation: StrictInt = Field(ge=1)
    erp_posting_id: StrictStr | None
    response_json: dict[str, Any] | None
    created_at: StrictStr
    updated_at: StrictStr


class CaseAuditResponse(StrictModel):
    tenant_id: NonEmpty
    tenant_short_code: NonEmpty
    actor_role: NonEmpty
    audit_events: list[AuditEventResponse]
    idempotency_records: list[IdempotencyRecordResponse]


class SimulatorRunRequest(StrictModel):
    scenario_id: ScenarioId


class SimulatorRunResponse(StrictModel):
    run_id: NonEmpty
    scenario_id: ScenarioId
    synthetic_demo_data: Literal[True]
    case_id: NonEmpty
    final_status: CaseStatus
    idempotency_outcome: Literal["ACCEPTED", "REPLAY_IGNORED"]
    erp_retry_count: StrictInt = Field(ge=0)
    audit_event_id: NonEmpty
    tenant_id: NonEmpty
    tenant_short_code: NonEmpty
    actor_role: NonEmpty
