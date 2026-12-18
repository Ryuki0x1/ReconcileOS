"""Authoritative pure policy checks; persistence, RBAC and ERP writes are external."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Literal, cast

from .decimal_math import DecimalInput, ThreeWayMatchResult, as_decimal
from .injection_scanner import InjectionScanResult, InjectionStatus


@dataclass(frozen=True)
class TenantPolicyConfig:
    version: int
    auto_approve_max_amount: DecimalInput
    auto_approve_max_pct: DecimalInput
    threshold_combination_mode: Literal["AND", "OR"]
    dual_approval_threshold_amount: DecimalInput
    inclusive_bounds: bool = True
    required_approvals_high_value: int = 2
    eligible_approver_roles: tuple[str, ...] = ("finance_approver",)

    def __post_init__(self) -> None:
        for name in (
            "auto_approve_max_amount",
            "auto_approve_max_pct",
            "dual_approval_threshold_amount",
        ):
            value = as_decimal(getattr(self, name))
            if value < 0:
                raise ValueError(f"{name} must be nonnegative")
            object.__setattr__(self, name, value)
        if self.threshold_combination_mode not in ("AND", "OR") or not isinstance(
            self.inclusive_bounds, bool
        ):
            raise ValueError("Invalid threshold configuration")
        if (
            isinstance(self.version, bool)
            or not isinstance(self.version, int)
            or self.version < 1
        ):
            raise ValueError("Policy version must be positive")
        if (
            isinstance(self.required_approvals_high_value, bool)
            or not isinstance(self.required_approvals_high_value, int)
            or self.required_approvals_high_value < 2
        ):
            raise ValueError("High-value cases require at least two approvers")
        if not self.eligible_approver_roles or any(
            not isinstance(role, str) or not role
            for role in self.eligible_approver_roles
        ):
            raise ValueError("At least one eligible approver role is required")


@dataclass(frozen=True)
class PolicyEvaluation:
    status: Literal["POLICY_BLOCKED", "HITL_PAUSED", "AUTO_APPROVED"]
    required_approvals: int
    can_override_by_approver: bool
    pause_reason: str | None
    policy_version: int


def evaluate_policy(
    match_result: ThreeWayMatchResult,
    policy: TenantPolicyConfig,
    scan_result: InjectionScanResult,
    *,
    currency_error: str | None = None,
) -> PolicyEvaluation:
    amount_limit = cast(Decimal, policy.auto_approve_max_amount)
    pct_limit = cast(Decimal, policy.auto_approve_max_pct)
    dual_threshold = cast(Decimal, policy.dual_approval_threshold_amount)
    required = (
        policy.required_approvals_high_value
        if match_result.exposure_amount >= dual_threshold
        else 1
    )
    scan_status = InjectionStatus(scan_result.status)
    if currency_error:
        return PolicyEvaluation(
            "POLICY_BLOCKED", required, False, "CURRENCY_MISMATCH", policy.version
        )
    if scan_status != InjectionStatus.CLEAN:
        return PolicyEvaluation(
            "POLICY_BLOCKED", required, False, scan_status.value, policy.version
        )
    if not match_result.header_reconciled:
        return PolicyEvaluation(
            "POLICY_BLOCKED",
            required,
            False,
            "HEADER_RECONCILIATION_FAILED",
            policy.version,
        )
    if match_result.has_missing_evidence:
        return PolicyEvaluation(
            "HITL_PAUSED",
            required,
            True,
            "MISSING_EVIDENCE",
            policy.version,
        )
    if any(
        line.evidence_status == "VARIANCE"
        and line.invoice_amount == line.eligible_payable_amount
        for line in match_result.lines
    ):
        return PolicyEvaluation(
            "HITL_PAUSED",
            required,
            True,
            "LINE_VARIANCE_WITHOUT_PAYABLE_DELTA",
            policy.version,
        )
    with localcontext() as ctx:
        ctx.prec = 100
        variance = max(
            abs(match_result.variance_amount), match_result.line_variance_total
        )
        baseline = match_result.matched_payable_total
        amount_ok = (
            variance <= amount_limit
            if policy.inclusive_bounds
            else variance < amount_limit
        )
        # Compare the exact ratio, not the rounded display percentage.
        percent_numerator = variance * 100
        percent_limit = pct_limit * baseline
        pct_ok = (
            percent_numerator <= percent_limit
            if policy.inclusive_bounds
            else percent_numerator < percent_limit
        )
        if baseline == 0:
            pct_ok = variance == 0 and (policy.inclusive_bounds or pct_limit > 0)
        within = (
            amount_ok and pct_ok
            if policy.threshold_combination_mode == "AND"
            else amount_ok or pct_ok
        )
        if baseline == 0 and variance != 0:
            within = False
    if (
        within
        and match_result.exposure_amount < dual_threshold
        and not (
            match_result.has_line_variance and match_result.line_variance_total == 0
        )
    ):
        return PolicyEvaluation("AUTO_APPROVED", 0, False, None, policy.version)
    return PolicyEvaluation(
        "HITL_PAUSED",
        required,
        True,
        "HIGH_VALUE" if required > 1 else "THRESHOLD_EXCEEDED",
        policy.version,
    )


class DuplicateApproverError(ValueError):
    """An actor may approve an intent only once."""


@dataclass(frozen=True)
class HumanDecisionResult:
    decision_outcome: Literal[
        "POSTED_TO_ERP",
        "AWAITING_SECOND_APPROVER",
        "CREDIT_MEMO_REQUESTED",
        "ESCALATED",
    ]
    approvals_received: tuple[str, ...]
    disputed_remainder: Decimal | None = None


@dataclass(frozen=True)
class ApprovalIntentRecord:
    actor_sub: str
    case_id: str
    checkpoint_version: int
    policy_version: int
    decision: str
    currency: str
    payable_amount: Decimal | None = None
    credit_memo_amount: Decimal | None = None

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, str) or not value.strip()
            for value in (self.actor_sub, self.case_id, self.decision, self.currency)
        ):
            raise ValueError("Approval intent identities and decision are required")
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 1
            for value in (self.checkpoint_version, self.policy_version)
        ):
            raise ValueError("Approval intent versions must be positive")
        for name in ("payable_amount", "credit_memo_amount"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, as_decimal(value))


def validate_human_decision(
    decision: Literal["APPROVE_POST", "SHORT_PAY", "REQUEST_CREDIT_MEMO", "ESCALATE"],
    *,
    case_status: str,
    scan_status: InjectionStatus | str,
    actor_sub: str,
    prior_approvals: Sequence[ApprovalIntentRecord],
    case_id: str,
    checkpoint_version: int,
    policy_version: int,
    currency: str,
    required_approvals: int,
    invoice_total: DecimalInput,
    eligible_payable_amount: DecimalInput,
    short_pay_amount: DecimalInput | None = None,
    credit_memo_amount: DecimalInput | None = None,
    currency_error: str | None = None,
) -> HumanDecisionResult:
    """Validate one decision; persistence and role authorization belong to the caller."""
    if decision not in ("APPROVE_POST", "SHORT_PAY", "REQUEST_CREDIT_MEMO", "ESCALATE"):
        raise ValueError("Unknown decision")
    if not isinstance(actor_sub, str) or not actor_sub.strip() or not case_id.strip():
        raise ValueError("Actor and case identity are required")
    if (
        isinstance(required_approvals, bool)
        or not isinstance(required_approvals, int)
        or required_approvals < 1
    ):
        raise ValueError("required_approvals must be positive")
    if any(
        isinstance(v, bool) or not isinstance(v, int) or v < 1
        for v in (checkpoint_version, policy_version)
    ):
        raise ValueError("Case and policy versions must be positive")
    if (
        len(currency) != 3
        or not currency.isascii()
        or not currency.isalpha()
        or not currency.isupper()
    ):
        raise ValueError("currency must be an uppercase three-letter code")
    status = InjectionStatus(scan_status)
    if decision == "ESCALATE":
        return HumanDecisionResult("ESCALATED", ())
    if (
        case_status == "POLICY_BLOCKED"
        or currency_error
        or status != InjectionStatus.CLEAN
    ):
        raise PermissionError(
            "Financial decision blocked; corrected evidence and fresh evaluation required"
        )
    if case_status not in ("HITL_PAUSED", "AWAITING_SECOND_APPROVER"):
        raise ValueError("Case is not awaiting a financial decision")
    total, eligible = as_decimal(invoice_total), as_decimal(eligible_payable_amount)
    if total < 0 or eligible < 0 or eligible > total:
        raise ValueError("Invalid invoice or eligible payable amount")
    if decision != "SHORT_PAY" and short_pay_amount is not None:
        raise ValueError("short_pay_amount is only valid for SHORT_PAY")
    if decision != "REQUEST_CREDIT_MEMO" and credit_memo_amount is not None:
        raise ValueError("credit_memo_amount is only valid for REQUEST_CREDIT_MEMO")
    payable = (
        total
        if decision == "APPROVE_POST"
        else as_decimal(short_pay_amount)
        if short_pay_amount is not None
        else None
    )
    credit = as_decimal(credit_memo_amount) if credit_memo_amount is not None else None
    remainder = None
    if decision == "SHORT_PAY":
        if payable is None or not 0 < payable <= eligible:
            raise ValueError("short_pay_amount exceeds eligible payable amount")
        with localcontext() as ctx:
            ctx.prec = 100
            remainder = total - payable
    if decision == "REQUEST_CREDIT_MEMO" and (credit is None or credit <= 0):
        raise ValueError("credit_memo_amount must be positive")
    matching = [
        record.actor_sub
        for record in prior_approvals
        if (
            record.case_id,
            record.checkpoint_version,
            record.policy_version,
            record.decision,
            record.currency,
            record.payable_amount,
            record.credit_memo_amount,
        )
        == (
            case_id,
            checkpoint_version,
            policy_version,
            decision,
            currency,
            payable,
            credit,
        )
    ]
    if any(not isinstance(actor, str) or not actor.strip() for actor in matching):
        raise ValueError("Prior approver identity is required")
    if len(set(matching)) != len(matching) or actor_sub in matching:
        raise DuplicateApproverError("An actor already approved this intent")
    if len(matching) >= required_approvals:
        raise ValueError("Approval requirement already satisfied")
    approvals = (*matching, actor_sub)
    outcome: Literal[
        "POSTED_TO_ERP",
        "AWAITING_SECOND_APPROVER",
        "CREDIT_MEMO_REQUESTED",
        "ESCALATED",
    ] = (
        "AWAITING_SECOND_APPROVER"
        if len(approvals) < required_approvals
        else "CREDIT_MEMO_REQUESTED"
        if decision == "REQUEST_CREDIT_MEMO"
        else "POSTED_TO_ERP"
    )
    return HumanDecisionResult(outcome, approvals, remainder)
