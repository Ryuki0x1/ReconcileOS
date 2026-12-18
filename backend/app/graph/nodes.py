"""Workflow nodes. Only primitive data crosses a checkpoint boundary."""

import hashlib
import hmac
import json
from asyncio import timeout
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, cast
from uuid import UUID

import httpx
from langgraph.types import interrupt

from app.api.errors import DomainError
from app.auth.rbac import get_capabilities
from app.domain.decimal_math import (
    GoodsReceipt,
    GoodsReceiptLine,
    Invoice,
    InvoiceLine,
    LineMatchResult,
    MixedCurrencyError,
    PurchaseOrder,
    PurchaseOrderLine,
    ThreeWayMatchResult,
    as_decimal,
    compute_three_way_match,
)
from app.domain.idempotency import compute_request_hash
from app.domain.injection_scanner import InjectionScanResult, InjectionStatus
from app.domain.injection_scanner import scan_untrusted_text as scan_text
from app.domain.policy_engine import (
    ApprovalIntentRecord,
    TenantPolicyConfig,
    evaluate_policy,
    validate_human_decision,
)
from app.domain.supplier_origin import trusted_supplier_evidence
from app.graph.state import GraphDependencies, ReconciliationState
from app.integrations.llm_provider import ResolutionProposal


def primitive(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise ValueError("Checkpoint timestamps must be timezone-aware")
        return value.astimezone(UTC).isoformat()
    if isinstance(value, (Decimal, UUID, float)):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return primitive(asdict(value))
    if isinstance(value, list | tuple):
        return [primitive(v) for v in value]
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise TypeError("Checkpoint dictionary keys must be strings")
        return {k: primitive(v) for k, v in value.items()}
    raise TypeError(f"Unsupported checkpoint value: {type(value).__name__}")


def _event(name: str, **details: Any) -> dict[str, Any]:
    return {"event": name, "at": datetime.now(UTC).isoformat(), **primitive(details)}


def _events(
    state: ReconciliationState, name: str, **details: Any
) -> list[dict[str, Any]]:
    return [*state.get("timeline_events", []), _event(name, **details)]


def _invoice(data: dict[str, Any]) -> Invoice:
    currency = data["currency"]
    lines = [
        InvoiceLine(
            str(x.get("line_id", x.get("line_number", ""))),
            str(x.get("sku", "")),
            x["quantity"],
            x["unit_price"],
            x.get("currency", currency),
        )
        for x in data["lines"]
    ]
    return Invoice(
        currency,
        lines,
        data.get("total"),
        data.get("tax_amount", "0"),
        data.get("fee_amount", "0"),
        data.get("rounding_adjustment", "0"),
    )


def _supplier_matches(invoice: dict[str, Any], po: dict[str, Any] | None) -> bool:
    if po is None:
        return True

    po_code, invoice_code = po.get("vendor_code"), invoice.get("vendor_code")
    return (isinstance(po_code, str) and bool(po_code)
            and isinstance(invoice_code, str) and po_code == invoice_code)



def _retrieval_query(invoice: dict[str, Any]) -> str:
    return " ".join([str(invoice.get("vendor_name", "")), str(invoice.get("invoice_id", "")),
                     *(str(line.get("sku", "")) for line in invoice.get("lines", []))])


def _match(data: dict[str, Any]) -> ThreeWayMatchResult:
    decimal_fields = {
        "invoice_qty",
        "invoice_unit_price",
        "invoice_amount",
        "po_qty",
        "po_unit_price",
        "po_amount",
        "receipt_qty",
        "amount_delta",
        "received_qty_delta",
        "unit_price_delta",
        "unit_price_pct_delta",
        "eligible_payable_amount",
    }
    lines: list[LineMatchResult] = []
    for line in data["lines"]:
        values: dict[str, Any] = {
            k: Decimal(v) if k in decimal_fields and v is not None else v
            for k, v in line.items()
        }
        lines.append(LineMatchResult(**values))
    total_fields = {
        "invoice_total",
        "matched_payable_total",
        "variance_amount",
        "variance_pct",
        "line_subtotal",
        "expected_header_total",
        "header_reconciliation_delta",
        "line_variance_total",
        "exposure_amount",
    }
    totals: dict[str, Any] = {
        k: Decimal(v) if k in total_fields and v is not None else v
        for k, v in data.items()
        if k != "lines"
    }
    return ThreeWayMatchResult(lines=lines, **totals)


def _scan(state: ReconciliationState) -> InjectionScanResult:
    data = state["scan"]
    return InjectionScanResult(
        InjectionStatus(state["injection_status"]),
        data["reasons"],
        data["redacted_spans"],
        data["sanitized_text"],
        data["sanitized_text"],
        "",
        data["scanned_at"],
    )


def _policy(data: dict[str, Any]) -> TenantPolicyConfig:
    return TenantPolicyConfig(
        version=data["version"],
        auto_approve_max_amount=data["auto_approve_max_amount"],
        auto_approve_max_pct=data["auto_approve_max_pct"],
        threshold_combination_mode=data["threshold_combination_mode"],
        dual_approval_threshold_amount=data["dual_approval_threshold_amount"],
        inclusive_bounds=data.get("inclusive_bounds", True),
        required_approvals_high_value=data.get("required_approvals_high_value", 2),
        eligible_approver_roles=tuple(
            data.get("eligible_approver_roles", ["finance_approver"])
        ),
    )


def ingest_normalize(state: ReconciliationState) -> dict[str, Any]:
    tenant, case = str(UUID(state["tenant_id"])), str(UUID(state["case_id"]))
    invoice = state["invoice"]
    # Financial inputs are validated before any serialization can conceal floats.
    parsed = _invoice(invoice)
    normalized = primitive(invoice)
    for line, parsed_line in zip(normalized["lines"], parsed.lines, strict=True):
        line["quantity"], line["unit_price"] = (
            str(parsed_line.quantity),
            str(parsed_line.unit_price),
        )
    for key in ("total", "tax_amount", "fee_amount", "rounding_adjustment"):
        if key in normalized and normalized[key] is not None:
            normalized[key] = str(as_decimal(invoice[key]))
    if (
        not isinstance(normalized.get("invoice_id"), str)
        or not normalized["invoice_id"]
    ):
        raise ValueError("invoice_id is required")
    return {
        "tenant_id": tenant,
        "case_id": case,
        "invoice": normalized,
        "dispute_email": primitive(state.get("dispute_email", {})),
        "checkpoint_version": state.get("checkpoint_version", 1),
        "status": "INGESTING",
        "pause_reason": None,
        "required_approvals": 0,
        "approvals_received": [],
        "human_decision": None,
        "rejection_outcome": None,
        "erp_posting_id": None,
        "currency_error": None,
        "supplier_evidence_verified": False,
        "supplier_mismatch": False,
        "citations": [],
        "timeline_events": [_event("INGESTED")],
    }


async def fetch_erp_3way(
    state: ReconciliationState, deps: GraphDependencies
) -> dict[str, Any]:
    invoice = state["invoice"]
    po = receipt = None
    start = len(getattr(deps.erp, "timeline_events", []))
    if invoice.get("po_number"):

        async def fetch(method: Any) -> dict[str, Any] | None:
            try:
                tenant_code = state.get("tenant_short_code")
                if tenant_code is not None:
                    return cast(dict[str, Any], await method(invoice["po_number"], tenant_code=tenant_code))
                return cast(dict[str, Any], await method(invoice["po_number"]))
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    return None
                raise

        po = await fetch(deps.erp.get_purchase_order)
        receipt = await fetch(deps.erp.get_goods_receipt)
    supplier_mismatch = not _supplier_matches(invoice, po)
    currency = invoice["currency"]

    def line_id(item: dict[str, Any]) -> str:
        return str(item.get("line_id", item.get("line_number", "")))

    p = (
        PurchaseOrder(
            po.get("currency", currency),
            [
                PurchaseOrderLine(
                    line_id(x),
                    str(x.get("sku", "")),
                    x["quantity"],
                    x["unit_price"],
                    x.get("currency", po.get("currency", currency)),
                )
                for x in po["items"]
            ],
        )
        if po and not supplier_mismatch
        else None
    )
    r = (
        GoodsReceipt(
            receipt.get("currency", currency),
            [
                GoodsReceiptLine(
                    line_id(x),
                    str(x.get("sku", "")),
                    x["received_quantity"],
                    x.get("currency", receipt.get("currency", currency)),
                )
                for x in receipt["items"]
            ],
        )
        if receipt and not supplier_mismatch
        else None
    )
    currency_error = None
    try:
        match = compute_three_way_match(_invoice(invoice), po=p, receipt=r)
    except MixedCurrencyError:
        currency_error = "CURRENCY_MISMATCH"
        match = compute_three_way_match(_invoice(invoice))
    for amount, digits in ((match.matched_payable_total, 14), (match.variance_amount, 14), (match.variance_pct, 5)):
        if amount is not None:
            exponent = amount.as_tuple().exponent
            if not isinstance(exponent, int) or abs(amount) >= Decimal(10) ** digits or exponent < -4:
                if (p is not None or r is not None) and currency_error is None:
                    return {"rejection_outcome": "erp_match_precision_v1"}
                raise DomainError(422, "FINANCIAL_PRECISION_EXCEEDED", "Calculated financial value exceeds supported precision")
    telemetry = primitive(getattr(deps.erp, "timeline_events", [])[start:])
    return {
        "match": primitive(match),
        "currency_error": currency_error,
        "supplier_mismatch": supplier_mismatch,
        "supplier_evidence_verified": po is not None and not supplier_mismatch,
        "timeline_events": _events(state, "ERP_MATCHED", attempts=telemetry),
    }


def scan_untrusted_text(
    state: ReconciliationState, deps: GraphDependencies
) -> dict[str, Any]:
    email = state.get("dispute_email", {})
    result = scan_text(
        email.get("body"),
        subject=email.get("subject"),
        scanner_available=deps.scanner_available,
    )
    metadata = [str(state["invoice"].get("vendor_name", "")), str(state["invoice"].get("invoice_id", "")),
                *(str(line.get("sku", "")) for line in state["invoice"].get("lines", []))]
    metadata_results = [scan_text(value, scanner_available=deps.scanner_available) for value in [*metadata, _retrieval_query(state["invoice"])]]
    verdict = result.status
    if any(item.status == InjectionStatus.SCAN_UNAVAILABLE for item in metadata_results):
        verdict = InjectionStatus.SCAN_UNAVAILABLE
    elif any(item.status == InjectionStatus.QUARANTINED for item in metadata_results):
        verdict = InjectionStatus.QUARANTINED
    scan = {
        "email_status": result.status.value,
        "email_detector_reason": ", ".join(result.reasons),
        "reasons": result.reasons + [reason for item in metadata_results for reason in item.reasons],
        "detector_reason": ", ".join(result.reasons + [reason for item in metadata_results for reason in item.reasons]),
        "redacted_spans": result.redacted_spans,
        "sanitized_text": result.redacted_plain_text,
        "scanned_at": result.scanned_at,
    }
    return {
        "scan": scan,
        "injection_status": verdict.value,
        "timeline_events": _events(state, "TEXT_SCANNED", status=verdict.value),
    }


async def retrieve_contract_clauses(
    state: ReconciliationState, deps: GraphDependencies
) -> dict[str, Any]:
    invoice = state["invoice"]
    query = _retrieval_query(invoice)
    scanned = scan_text(query, scanner_available=deps.scanner_available)
    if scanned.status != InjectionStatus.CLEAN:
        return {"citations": [], "injection_status": scanned.status.value, "scan": {**state["scan"], "reasons": scanned.reasons}}
    vendor = str(invoice.get("vendor_name", "")) or None
    citations = await deps.retriever.retrieve_clauses(
        state["tenant_id"], query_text=query, vendor_name=vendor
    )
    return {"citations": primitive(citations)}


async def propose_resolution_llm(
    state: ReconciliationState, deps: GraphDependencies
) -> dict[str, Any]:
    if state["injection_status"] != "CLEAN":
        return {
            "llm_proposal": {
                "recommended_action": "BLOCKED",
                "reason": "Untrusted text blocked",
            }
        }
    proposal = await deps.llm.propose_resolution(
        case_context={
            "injection_status": state["injection_status"],
            "vendor_name": state["invoice"].get("vendor_name"),
            "invoice_total": state["match"].get("invoice_total"),
            "match": state["match"],
            "match_result": state["match"],
            "citations": state.get("citations", []),
            "sanitized_text": state["scan"]["sanitized_text"],
        }
    )
    input_scan = proposal._input_scan if isinstance(proposal, ResolutionProposal) else None
    if hasattr(proposal, "model_dump"):
        proposal = proposal.model_dump()
    if not isinstance(proposal, dict):
        raise TypeError("LLM proposal must be an object")
    if input_scan is not None:
        return {"llm_proposal": primitive(proposal), "injection_status": "QUARANTINED",
                "scan": {**state["scan"], "provider_input": input_scan}}
    return {"llm_proposal": primitive(proposal)}


def _validate(
    state: ReconciliationState,
    decision: dict[str, Any],
    policy: TenantPolicyConfig,
    prior: list[dict[str, Any]],
) -> Any:
    action = decision["decision"]
    actor = decision["actor_sub"]
    role = decision["actor_role"]
    caps = get_capabilities(
        role,
        case_status="HITL_PAUSED",
        injection_status=state["injection_status"],
        actor_sub=actor,
        approvals_received=prior,
    )
    capability = {
        "APPROVE_POST": "approve_post",
        "SHORT_PAY": "short_pay",
        "REQUEST_CREDIT_MEMO": "request_credit_memo",
        "ESCALATE": "escalate",
    }.get(action)
    if action != "ESCALATE" and any(item.get("actor_sub") == actor for item in prior):
        raise PermissionError("Approver already approved this case")
    if capability is None or not caps.get(capability):
        raise PermissionError("Decision denied by RBAC")
    if action != "ESCALATE" and role not in policy.eligible_approver_roles:
        raise PermissionError("Approver role is not eligible under current policy")
    records = [ApprovalIntentRecord(**record) for record in prior]
    match = state["match"]
    return validate_human_decision(
        cast(
            Literal["APPROVE_POST", "SHORT_PAY", "REQUEST_CREDIT_MEMO", "ESCALATE"],
            action,
        ),
        case_status="HITL_PAUSED",
        scan_status=state["injection_status"],
        actor_sub=actor,
        prior_approvals=records,
        case_id=state["case_id"],
        checkpoint_version=state.get("checkpoint_version", 1),
        policy_version=policy.version,
        currency=match["currency"],
        required_approvals=max(1, state["required_approvals"]),
        invoice_total=match["invoice_total"],
        eligible_payable_amount=match["matched_payable_total"],
        short_pay_amount=decision.get("short_pay_amount"),
        credit_memo_amount=decision.get("credit_memo_amount"),
        currency_error=state.get("currency_error"),
    )


async def evaluate_deterministic_policy(
    state: ReconciliationState, deps: GraphDependencies
) -> dict[str, Any]:
    snapshot = primitive(await deps.policy_loader(state["tenant_id"]))
    policy = _policy(snapshot)
    evaluation = evaluate_policy(
        _match(state["match"]),
        policy,
        _scan(state),
        currency_error=state.get("currency_error"),
    )
    result: dict[str, Any] = {
        "policy": snapshot,
        "policy_version": policy.version,
        "policy_evaluation": primitive(evaluation),
        "required_approvals": evaluation.required_approvals,
        "pause_reason": evaluation.pause_reason,
        "status": evaluation.status,
    }
    decision = state.get("human_decision")
    if not trusted_supplier_evidence(state) and evaluation.status != "POLICY_BLOCKED":
        if state.get("supplier_mismatch"):
            pause_reason = "SUPPLIER_MISMATCH"
        elif evaluation.pause_reason == "MISSING_EVIDENCE":
            pause_reason = "MISSING_EVIDENCE"
        else:
            pause_reason = "SUPPLIER_IDENTITY_UNVERIFIED"
        result.update(
            status="HITL_PAUSED",
            pause_reason=pause_reason,
            required_approvals=max(1, evaluation.required_approvals),
        )
        if decision and decision.get("decision") == "ESCALATE":
            result["status"] = "ESCALATED"
        return result
    if decision:
        if evaluation.status == "POLICY_BLOCKED":
            result.update(approvals_received=[], human_decision=None)
        elif state.get("policy_version") != policy.version:
            result.update(
                status="HITL_PAUSED",
                approvals_received=[],
                human_decision=None,
                required_approvals=max(1, evaluation.required_approvals),
                pause_reason="POLICY_CHANGED",
            )
        else:
            approvals = state.get("approvals_received", [])
            interim = cast(
                ReconciliationState,
                {**state, "required_approvals": max(1, evaluation.required_approvals)},
            )
            checked = _validate(
                interim,
                decision,
                policy,
                approvals[:-1] if decision["decision"] != "ESCALATE" else [],
            )
            result["status"] = (
                "ESCALATED"
                if checked.decision_outcome == "ESCALATED"
                else "HITL_PAUSED"
                if checked.decision_outcome == "AWAITING_SECOND_APPROVER"
                else "READY_TO_POST"
            )
            if result["status"] == "HITL_PAUSED":
                result["pause_reason"] = "AWAITING_SECOND_APPROVER"
    return result


async def human_approval_gate(
    state: ReconciliationState, deps: GraphDependencies
) -> dict[str, Any]:
    payload = {
        "case_id": state["case_id"],
        "tenant_id": state["tenant_id"],
        "pause_reason": state.get("pause_reason"),
        "required_role": "finance_approver",
        "required_approvals": state["required_approvals"],
        "approvals_received": state.get("approvals_received", []),
        "policy_version": state["policy_version"],
        "checkpoint_version": state.get("checkpoint_version", 1),
        "eligible_payable_total": state["match"]["matched_payable_total"],
        "recommended_action": state.get("llm_proposal", {}).get("recommended_action"),
    }
    while True:
        value = interrupt(payload)
        snapshot = primitive(await deps.policy_loader(state["tenant_id"]))
        policy = _policy(snapshot)
        if isinstance(value, dict) and value.get("expected_policy_version", state["policy_version"]) != policy.version:
            payload = {**payload, "stale_policy_conflict": True, "current_policy_version": policy.version}
            continue
        evaluation = evaluate_policy(
            _match(state["match"]),
            policy,
            _scan(state),
            currency_error=state.get("currency_error"),
        )
        if evaluation.status == "POLICY_BLOCKED":
            return {
                "human_decision": None,
                "approvals_received": [],
                "policy_version": policy.version,
            }
        approvals = (
            state.get("approvals_received", [])
            if state["policy_version"] == policy.version
            else []
        )
        interim = cast(
            ReconciliationState,
            {**state, "required_approvals": max(1, evaluation.required_approvals)},
        )
        try:
            if not isinstance(value, dict):
                raise TypeError("Decision must be an object")
            compute_request_hash(value)
            decision = primitive(value)
            if not trusted_supplier_evidence(state) and decision.get("decision") != "ESCALATE":
                raise PermissionError("Supplier identity must be reconciled before financial decisions")
            _validate(interim, decision, policy, approvals)
        except (
            ValueError,
            TypeError,
            PermissionError,
            KeyError,
            ArithmeticError,
        ) as exc:
            payload = {
                **payload,
                "validation_error": str(exc),
                "policy_version": policy.version,
                "required_approvals": max(1, evaluation.required_approvals),
                "approvals_received": approvals,
            }
            continue
        break
    if decision["decision"] != "ESCALATE":
        action = decision["decision"]
        payable = (
            state["match"]["invoice_total"]
            if action == "APPROVE_POST"
            else str(as_decimal(decision["short_pay_amount"]))
            if action == "SHORT_PAY"
            else None
        )
        credit = (
            str(as_decimal(decision["credit_memo_amount"]))
            if action == "REQUEST_CREDIT_MEMO"
            else None
        )
        approvals = [
            *approvals,
            {
                "actor_sub": decision["actor_sub"],
                "case_id": state["case_id"],
                "checkpoint_version": state.get("checkpoint_version", 1),
                "policy_version": policy.version,
                "decision": action,
                "currency": state["match"]["currency"],
                "payable_amount": payable,
                "credit_memo_amount": credit,
            },
        ]
    return {
        "human_decision": decision,
        "approvals_received": approvals,
        "policy_version": policy.version,
        "timeline_events": _events(
            state,
            "HUMAN_DECISION",
            actor_sub=decision["actor_sub"],
            decision=decision["decision"],
        ),
    }


async def post_erp_resolution(
    state: ReconciliationState, deps: GraphDependencies
) -> dict[str, Any]:
    if not trusted_supplier_evidence(state) and not all(
        field in state for field in ("tenant_id", "case_id", "match")
    ):
        return {"status": "ESCALATED", "pause_reason": "SUPPLIER_IDENTITY_UNVERIFIED",
                "approvals_received": [], "human_decision": None,
                "timeline_events": _events(state, "ERP_POST_DEFERRED", reason="SUPPLIER_IDENTITY_UNVERIFIED")}
    decision = state.get("human_decision") or {"decision": "AUTO_APPROVED"}
    action = decision["decision"]
    match = state["match"]
    payable = (
        decision["short_pay_amount"]
        if decision.get("short_pay_amount") is not None
        else match["invoice_total"]
    )
    payload = {
        "tenant_id": state["tenant_id"],
        "decision": action,
        "payable_amount": format(as_decimal(payable), "f"),
        "currency": match["currency"],
        "note": (
            f"Credit memo requested: {as_decimal(decision['credit_memo_amount'])}"
            if action == "REQUEST_CREDIT_MEMO"
            else "ReconcileOS deterministic resolution"
        ),
    }
    key = state.get("idempotency_key") or f"case:{state['case_id']}"
    scope = "erp_resolution"
    if not trusted_supplier_evidence(state):
        record = await deps.idempotency.find_accepted(state["tenant_id"], key, payload)
        if record is not None:
            return {
                "idempotency_key": key, "idempotency_action": "REPLAY_RETURN_EXISTING",
                "idempotency_attempt_generation": record["attempt_generation"],
                "erp_posting_id": record["erp_posting_id"],
                "status": {"AUTO_APPROVED": "AUTO_APPROVED", "APPROVE_POST": "APPROVED_POSTED",
                           "SHORT_PAY": "RESOLVED_SHORT_PAY",
                           "REQUEST_CREDIT_MEMO": "RESOLVED_CREDIT_MEMO"}[action],
                "timeline_events": _events(state, "ERP_REPLAY"),
            }
        return {"status": "ESCALATED", "pause_reason": "SUPPLIER_IDENTITY_UNVERIFIED",
                "approvals_received": [], "human_decision": None,
                "timeline_events": _events(state, "ERP_POST_DEFERRED", reason="SUPPLIER_IDENTITY_UNVERIFIED")}
    reservation = await deps.idempotency.reserve(
        state["tenant_id"], scope, key, payload,
        expected_policy_version=state["policy_version"],
    )
    choice = reservation["action"]
    if choice == "POLICY_CHANGED":
        return {
            "status": "ESCALATED", "pause_reason": "POLICY_CHANGED",
            "policy_version": reservation["current_policy_version"],
            "approvals_received": [], "human_decision": None,
            "timeline_events": _events(state, "ERP_POST_DEFERRED", reason=choice),
        }
    base: dict[str, Any] = {
        "idempotency_key": key,
        "idempotency_action": choice,
        "idempotency_attempt_generation": reservation["attempt_generation"],
    }
    final_status = {
        "AUTO_APPROVED": "AUTO_APPROVED",
        "APPROVE_POST": "APPROVED_POSTED",
        "SHORT_PAY": "RESOLVED_SHORT_PAY",
        "REQUEST_CREDIT_MEMO": "RESOLVED_CREDIT_MEMO",
    }[action]
    if choice == "REPLAY_RETURN_EXISTING":
        posting = reservation["record"].get("erp_posting_id")
        if not posting:
            raise RuntimeError("Accepted reservation is missing ERP posting ID")
        return {
            **base,
            "erp_posting_id": posting,
            "status": final_status,
            "timeline_events": _events(state, "ERP_REPLAY"),
        }
    receipt_reason = "ERP_RECEIPT_UNVERIFIABLE"
    # POST hashes the normalized five-string Resolution object with these JSON settings.
    wire_digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    async def reconcile_receipt() -> str | None:
        nonlocal receipt_reason
        # Receipt lookup is optional for synthetic adapters. Absence is inconclusive.
        lookup = getattr(deps.erp, "get_posting_receipt", None)
        posting = None
        if callable(lookup):
            try:
                async with timeout(2):
                    receipt = await lookup(state["tenant_id"], state["invoice"]["invoice_id"], key)
                if isinstance(receipt, dict):
                    digest = receipt.get("payload_hash")
                    receipt_id = receipt.get("erp_posting_id")
                    if isinstance(digest, str) and hmac.compare_digest(digest, wire_digest):
                        posting = str(UUID(receipt_id))
                    else:
                        receipt_reason = "ERP_RECEIPT_PAYLOAD_MISMATCH"
            except Exception:  # noqa: BLE001 - unavailable evidence leaves outcome unknown.
                posting = None
        if posting:
            await deps.idempotency.reconcile_unknown(
                state["tenant_id"], scope, key, payload, "ACCEPTED",
                attempt_generation=reservation["attempt_generation"],
                erp_posting_id=posting,
            )
            return posting
        return None

    if choice == "RECONCILE_UNKNOWN":
        posting = await reconcile_receipt()
        if posting:
            return {
                **base, "erp_posting_id": posting, "status": final_status,
                "timeline_events": _events(state, "ERP_RECEIPT_RECONCILED"),
            }
    if choice not in ("PROCEED_NEW", "RETRY_AFTER_FAILURE"):
        return {
            **base,
            "status": "ESCALATED",
            "pause_reason": "RECONCILE_UNKNOWN" if choice == "ERP_INTENT_UNCERTAIN" else choice,
            "timeline_events": _events(state, "ERP_POST_DEFERRED", reason=receipt_reason if choice == "RECONCILE_UNKNOWN" else choice),
        }
    generation = reservation["attempt_generation"]
    if not await deps.idempotency.authorize_dispatch(
        state["tenant_id"], scope, key, payload, attempt_generation=generation,
    ):
        return {
            **base, "status": "ESCALATED", "pause_reason": "RECONCILE_UNKNOWN",
            "timeline_events": _events(state, "ERP_POST_DEFERRED", reason="DISPATCH_NOT_AUTHORIZED"),
        }
    start = len(getattr(deps.erp, "timeline_events", []))
    try:
        response = await deps.erp.post_resolution(
            state["invoice"]["invoice_id"], key, payload
        )
    except httpx.HTTPStatusError as exc:
        if 400 <= exc.response.status_code < 500 and exc.response.status_code not in (
            408,
            429,
        ):
            await deps.idempotency.complete(
                state["tenant_id"],
                scope,
                key,
                payload,
                "FAILED",
                attempt_generation=generation,
            )
            return {**base, "status": "ESCALATED", "pause_reason": "ERP_REJECTED"}
        response = {"status": "UNKNOWN_OUTCOME"}
    except Exception:  # noqa: BLE001 - an adapter error may follow an ERP commit.
        response = {"status": "UNKNOWN_OUTCOME"}
    telemetry = primitive(getattr(deps.erp, "timeline_events", [])[start:])
    posting = response.get("erp_posting_id")
    if (
        response.get("status") == "UNKNOWN_OUTCOME"
        or not isinstance(posting, str)
        or not posting
    ):
        await deps.idempotency.complete(
            state["tenant_id"],
            scope,
            key,
            payload,
            "UNKNOWN",
            attempt_generation=generation,
            response={"wire_digest": wire_digest, "action": action},
        )
        posting = await reconcile_receipt()
        if posting:
            return {
                **base, "erp_posting_id": posting, "status": final_status,
                "timeline_events": _events(
                    state, "ERP_RECEIPT_RECONCILED", attempts=telemetry
                ),
            }
        return {
            **base,
            "status": "HITL_PAUSED",
            "pause_reason": "UNKNOWN_OUTCOME",
            "timeline_events": _events(
                state, "ERP_UNKNOWN_OUTCOME", reason=receipt_reason, attempts=telemetry
            ),
        }
    await deps.idempotency.complete(
        state["tenant_id"],
        scope,
        key,
        payload,
        "ACCEPTED",
        attempt_generation=generation,
        erp_posting_id=posting,
        response=primitive(response),
    )
    return {
        **base,
        "status": final_status,
        "erp_posting_id": posting,
        "timeline_events": _events(state, "ERP_POSTED", attempts=telemetry),
    }


def finalize_blocked(state: ReconciliationState) -> dict[str, Any]:
    return {
        "status": "POLICY_BLOCKED",
        "timeline_events": _events(state, "POLICY_BLOCKED"),
    }


def finalize_intake_rejection(state: ReconciliationState) -> dict[str, Any]:
    return {
        "status": "INTAKE_REJECTED",
        "pause_reason": "FINANCIAL_PRECISION_EXCEEDED",
        "required_approvals": 0,
        "approvals_received": [],
        "human_decision": None,
        "erp_posting_id": None,
        "timeline_events": _events(state, "INTAKE_REJECTED"),
    }


def finalize_escalated(state: ReconciliationState) -> dict[str, Any]:
    return {"status": "ESCALATED", "timeline_events": _events(state, "ESCALATED")}
