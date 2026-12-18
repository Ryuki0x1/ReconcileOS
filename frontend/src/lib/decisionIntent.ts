import type { ApiError } from "../api/client";
import type {
  CaseDecisionRequest,
  CaseDecisionResponse,
  CaseDetailResponse,
  CaseStatus,
  DecisionType,
  IdempotencyRecordResponse,
} from "../api/types";
import { isValidDecimalString, isValidMoneyString } from "./decimal";

export type DecisionIntentStatus = "in_flight" | "ambiguous";

export interface UnresolvedDecisionIntent {
  idempotencyKey: string;
  decision: DecisionType;
  note: string;
  shortPayAmount: string | null;
  creditMemoAmount: string | null;
  escalationTarget: string | null;
  expectedCheckpointVersion: number;
  expectedPolicyVersion: number;
  status: DecisionIntentStatus;
  seenInFlightConflict: boolean;
  seenStaleConflict: boolean;
  minReconcileRefreshToken: number;
  startedAt: string;
  originalErrorCode: string | null;
  originalErrorMessage: string | null;
  originalErrorDetail: string | null;
  originalCorrelationId: string | null;
  failedAt: string | null;
  lastRetryErrorCode: string | null;
  lastRetryErrorMessage: string | null;
  lastRetryErrorDetail: string | null;
  lastRetryCorrelationId: string | null;
  lastRetryAt: string | null;
}

export interface DecisionAttemptError {
  errorCode: string;
  errorMessage: string;
  errorDetail: string | null;
  correlationId: string | null;
  at: string;
}

export interface SubmitErrorState {
  kind: "blocked" | "conflict" | "unknown" | "error";
  message: string;
  detail?: string;
  code?: string;
  correlationId?: string;
  idempotencyKey?: string;
}

export interface DecisionFeedbackState {
  receipt: CaseDecisionResponse | null;
  submitError: SubmitErrorState | null;
}

export const TERMINAL_CASE_STATUSES: ReadonlySet<CaseStatus> = new Set<CaseStatus>([
  "AUTO_APPROVED",
  "APPROVED_POSTED",
  "ESCALATED",
  "RESOLVED_SHORT_PAY",
  "RESOLVED_CREDIT_MEMO",
]);

export function decisionIntentKey(tenantId: string, actorSub: string, caseId: string): string {
  return `${tenantId}:${actorSub}:${caseId}`;
}

export function intentToDecisionPayload(intent: UnresolvedDecisionIntent): CaseDecisionRequest {
  return {
    decision: intent.decision,
    note: intent.note,
    expected_checkpoint_version: intent.expectedCheckpointVersion,
    expected_policy_version: intent.expectedPolicyVersion,
    short_pay_amount: intent.shortPayAmount,
    credit_memo_amount: intent.creditMemoAmount,
    escalation_target: intent.escalationTarget,
  };
}

export function createInFlightIntent(
  payload: CaseDecisionRequest,
  idempotencyKey: string,
  startedAt: string,
): UnresolvedDecisionIntent {
  return {
    idempotencyKey,
    decision: payload.decision,
    note: payload.note,
    shortPayAmount: payload.short_pay_amount,
    creditMemoAmount: payload.credit_memo_amount,
    escalationTarget: payload.escalation_target,
    expectedCheckpointVersion: payload.expected_checkpoint_version,
    expectedPolicyVersion: payload.expected_policy_version,
    status: "in_flight",
    seenInFlightConflict: false,
    seenStaleConflict: false,
    minReconcileRefreshToken: 0,
    startedAt,
    originalErrorCode: null,
    originalErrorMessage: null,
    originalErrorDetail: null,
    originalCorrelationId: null,
    failedAt: null,
    lastRetryErrorCode: null,
    lastRetryErrorMessage: null,
    lastRetryErrorDetail: null,
    lastRetryCorrelationId: null,
    lastRetryAt: null,
  };
}

export function mergeUnresolvedIntentError(
  intent: UnresolvedDecisionIntent,
  err: DecisionAttemptError,
): UnresolvedDecisionIntent {
  const seenInFlightConflict =
    intent.seenInFlightConflict || err.errorCode === "IDEMPOTENCY_IN_FLIGHT";
  const seenStaleConflict =
    intent.seenStaleConflict || err.errorCode === "STALE_CASE_CONFLICT";
  if (intent.originalErrorCode === null) {
    return {
      ...intent,
      status: "ambiguous",
      seenInFlightConflict,
      seenStaleConflict,
      originalErrorCode: err.errorCode,
      originalErrorMessage: err.errorMessage,
      originalErrorDetail: err.errorDetail,
      originalCorrelationId: err.correlationId,
      failedAt: err.at,
    };
  }
  return {
    ...intent,
    status: "ambiguous",
    seenInFlightConflict,
    seenStaleConflict,
    lastRetryErrorCode: err.errorCode,
    lastRetryErrorMessage: err.errorMessage,
    lastRetryErrorDetail: err.errorDetail,
    lastRetryCorrelationId: err.correlationId,
    lastRetryAt: err.at,
  };
}

export interface ReconciliationCheckInput {
  intent: UnresolvedDecisionIntent;
  caseId: string;
  caseStatus: CaseStatus;
  auditRecords: ReadonlyArray<
    Pick<IdempotencyRecordResponse, "scope" | "idempotency_key" | "outcome">
  >;
  canReadAudit: boolean;
  auditFreshForIntent: boolean;
  caseDetailFreshForIntent: boolean;
}

export function shouldClearUnresolvedIntent(input: ReconciliationCheckInput): boolean {
  if (input.intent.status === "in_flight") {
    return false;
  }
  if (input.canReadAudit && input.auditFreshForIntent) {
    const expectedScope = `decision:${input.caseId}`;
    const matching = input.auditRecords.filter(
      (record) =>
        record.scope === expectedScope &&
        record.idempotency_key === input.intent.idempotencyKey,
    );
    if (
      matching.some((record) => record.outcome === "UNKNOWN" || record.outcome === "IN_FLIGHT")
    ) {
      return false;
    }
    if (matching.some((record) => record.outcome === "ACCEPTED" || record.outcome === "FAILED")) {
      return true;
    }
  }
  if (
    input.intent.seenInFlightConflict ||
    input.intent.originalErrorCode === "IDEMPOTENCY_IN_FLIGHT" ||
    input.intent.lastRetryErrorCode === "IDEMPOTENCY_IN_FLIGHT" ||
    input.intent.seenStaleConflict ||
    input.intent.originalErrorCode === "STALE_CASE_CONFLICT" ||
    input.intent.lastRetryErrorCode === "STALE_CASE_CONFLICT"
  ) {
    return false;
  }
  if (TERMINAL_CASE_STATUSES.has(input.caseStatus)) {
    if (input.caseDetailFreshForIntent !== true) {
      return false;
    }
    return input.canReadAudit ? input.auditFreshForIntent : true;
  }
  return false;
}

const VALID_CASE_STATUSES: ReadonlySet<string> = new Set([
  "HITL_PAUSED",
  "AUTO_APPROVED",
  "APPROVED_POSTED",
  "POLICY_BLOCKED",
  "ESCALATED",
  "RESOLVED_SHORT_PAY",
  "RESOLVED_CREDIT_MEMO",
]);

const VALID_ACTOR_ROLES: ReadonlySet<string> = new Set([
  "analyst",
  "finance_approver",
  "tenant_admin",
  "auditor",
]);

const VALID_DECISION_OUTCOMES: ReadonlySet<string> = new Set([
  "POSTED_TO_ERP",
  "AWAITING_SECOND_APPROVER",
  "CREDIT_MEMO_REQUESTED",
  "ESCALATED",
  "REPLAY_IGNORED",
]);

const VALID_IDEMPOTENCY_CHAIN_OUTCOMES: ReadonlySet<string> = new Set([
  "ACCEPTED",
  "REPLAY_IGNORED",
]);

const DEFINITIVE_409_ERROR_CODES: ReadonlySet<string> = new Set([
  "INVALID_CASE_STATE",
  "IDEMPOTENCY_PAYLOAD_MISMATCH",
  "IDEMPOTENCY_KEY_CONFLICT",
  "DUPLICATE_INVOICE",
  "WORKFLOW_NOT_RESUMABLE",
  "ERP_POST_DEFERRED",
  "DUPLICATE_APPROVER",
]);

const DEFINITIVE_502_ERROR_CODES: ReadonlySet<string> = new Set([
  "ERP_REJECTED",
  "ERP_UNAVAILABLE",
  "WORKFLOW_RESUME_FAILED",
  "WORKFLOW_EXECUTION_FAILED",
  "WORKFLOW_INVALID_STATE",
]);

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    return false;
  }
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

const ALLOWED_APPROVAL_RECORD_KEYS: ReadonlySet<string> = new Set([
  "actor_sub",
  "case_id",
  "checkpoint_version",
  "policy_version",
  "decision",
  "currency",
  "payable_amount",
  "credit_memo_amount",
]);

const ALLOWED_DECISION_RECEIPT_KEYS: ReadonlySet<string> = new Set([
  "tenant_id",
  "tenant_short_code",
  "actor_role",
  "case_id",
  "status",
  "decision_outcome",
  "idempotency_outcome",
  "idempotency_key",
  "erp_posting_id",
  "approvals_received",
  "required_approvals",
  "audit_event_id",
]);

export function isValidApprovalRecord(raw: unknown): boolean {
  if (!isPlainObject(raw)) {
    return false;
  }
  if (!Object.keys(raw).every((key) => ALLOWED_APPROVAL_RECORD_KEYS.has(key))) {
    return false;
  }
  if (
    !isNonEmptyString(raw.actor_sub) ||
    !isNonEmptyString(raw.case_id) ||
    typeof raw.checkpoint_version !== "number" ||
    !Number.isInteger(raw.checkpoint_version) ||
    raw.checkpoint_version < 1 ||
    typeof raw.policy_version !== "number" ||
    !Number.isInteger(raw.policy_version) ||
    raw.policy_version < 1 ||
    !isNonEmptyString(raw.decision) ||
    typeof raw.currency !== "string" ||
    !/^[A-Z]{3}$/.test(raw.currency)
  ) {
    return false;
  }
  const payableAmountValid =
    raw.payable_amount === null ||
    raw.payable_amount === undefined ||
    (typeof raw.payable_amount === "string" && isValidDecimalString(raw.payable_amount));
  const creditMemoAmountValid =
    raw.credit_memo_amount === null ||
    raw.credit_memo_amount === undefined ||
    (typeof raw.credit_memo_amount === "string" && isValidMoneyString(raw.credit_memo_amount));
  return payableAmountValid && creditMemoAmountValid;
}

export function isValidDecisionReceipt(
  raw: unknown,
  expected: { caseId: string; idempotencyKey: string; tenantId: string },
): raw is CaseDecisionResponse {
  if (!isPlainObject(raw)) {
    return false;
  }
  const keys = Object.keys(raw);
  if (
    keys.length !== ALLOWED_DECISION_RECEIPT_KEYS.size ||
    !keys.every((key) => ALLOWED_DECISION_RECEIPT_KEYS.has(key))
  ) {
    return false;
  }
  return (
    raw.tenant_id === expected.tenantId &&
    isNonEmptyString(raw.tenant_short_code) &&
    typeof raw.actor_role === "string" &&
    VALID_ACTOR_ROLES.has(raw.actor_role) &&
    raw.case_id === expected.caseId &&
    typeof raw.status === "string" &&
    VALID_CASE_STATUSES.has(raw.status) &&
    typeof raw.decision_outcome === "string" &&
    VALID_DECISION_OUTCOMES.has(raw.decision_outcome) &&
    typeof raw.idempotency_outcome === "string" &&
    VALID_IDEMPOTENCY_CHAIN_OUTCOMES.has(raw.idempotency_outcome) &&
    raw.idempotency_key === expected.idempotencyKey &&
    (raw.erp_posting_id === null || typeof raw.erp_posting_id === "string") &&
    Array.isArray(raw.approvals_received) &&
    raw.approvals_received.every(isValidApprovalRecord) &&
    typeof raw.required_approvals === "number" &&
    Number.isInteger(raw.required_approvals) &&
    raw.required_approvals >= 0 &&
    isNonEmptyString(raw.audit_event_id)
  );
}

export function isDefinitiveDecisionRejection(error: ApiError): boolean {
  if (error.kind !== "http") {
    return false;
  }
  const { status } = error;
  if (status === 400 || status === 403 || status === 404 || status === 422) {
    return true;
  }
  const errorCode =
    error.body && typeof error.body.error_code === "string" ? error.body.error_code : "";
  if (status === 409) {
    return DEFINITIVE_409_ERROR_CODES.has(errorCode);
  }
  if (status === 502) {
    return DEFINITIVE_502_ERROR_CODES.has(errorCode);
  }
  return false;
}

function canonicalize(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(canonicalize);
  }
  if (value !== null && typeof value === "object") {
    const record = value as Record<string, unknown>;
    const sorted: Record<string, unknown> = {};
    for (const key of Object.keys(record).sort()) {
      sorted[key] = canonicalize(record[key]);
    }
    return sorted;
  }
  return value;
}

export function canonicalJson(value: unknown): string {
  return JSON.stringify(canonicalize(value));
}

export function caseSnapshotKey(detail: CaseDetailResponse): string {
  const summary = detail.case_summary;
  return canonicalJson({
    case_summary: {
      id: summary.id,
      external_invoice_id: summary.external_invoice_id,
      vendor_name: summary.vendor_name,
      po_number: summary.po_number,
      currency: summary.currency,
      invoice_total: summary.invoice_total,
      matched_payable_total: summary.matched_payable_total,
      variance_amount: summary.variance_amount,
      variance_pct: summary.variance_pct,
      variance_basis: summary.variance_basis,
      status: summary.status,
      pause_reason: summary.pause_reason,
      policy_version: summary.policy_version,
      evaluated_policy_version: summary.evaluated_policy_version,
      checkpoint_version: summary.checkpoint_version,
      approvals_received: summary.approvals_received,
      required_approvals: summary.required_approvals,
      injection_status: summary.injection_status,
      erp_posting_id: summary.erp_posting_id,
      llm_provider: summary.llm_provider,
      llm_proposal: summary.llm_proposal,
    },
    ledger_lines: detail.ledger_lines,
    provider_input_scan: detail.provider_input_scan,
    contract_citations: detail.contract_citations,
    dispute_email: detail.dispute_email,
    allowed_actions: detail.allowed_actions,
    lock_reasons: detail.lock_reasons,
  });
}
