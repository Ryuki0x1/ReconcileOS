import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  ArrowRight,
  Check,
  Copy,
  Lock,
  RefreshCw,
  RotateCcw,
  ScrollText,
  TriangleExclamationPoint,
} from "lucide-react";
import type { ApiClient } from "../api/client";
import { ApiError, isRequestAborted } from "../api/client";
import type {
  CapabilitySet,
  CaseAuditResponse,
  CaseDecisionRequest,
  CaseDecisionResponse,
  CaseDetailResponse,
  DecisionType,
} from "../api/types";
import { createLinkedAbort } from "../lib/abort";
import {
  caseSnapshotKey,
  shouldClearUnresolvedIntent,
  type DecisionFeedbackState,
  type SubmitErrorState,
  type UnresolvedDecisionIntent,
} from "../lib/decisionIntent";
import {
  compareDecimalStrings,
  formatDecimalString,
  isPositiveMoneyInput,
  isValidDecimalString,
} from "../lib/decimal";
import { createDecisionIdempotencyKey } from "../lib/keys";
import {
  apiErrorDetailText,
  DECISION_OPTIONS,
  decisionLabel,
  decisionOutcomeLabel,
  formatInteger,
  formatTimestampWithUtc,
  hashPrefix,
  idempotencyOutcomeLabel,
  safePrettyJson,
} from "../lib/format";
import { Button } from "./Button";
import { IdempotencyOutcomeBadge } from "./StatusBadge";
import { Tabs } from "./Tabs";

type DecisionCapability = "approve_post" | "short_pay" | "request_credit_memo" | "escalate";

const DECISION_CAPABILITY: Record<DecisionType, DecisionCapability> = {
  APPROVE_POST: "approve_post",
  SHORT_PAY: "short_pay",
  REQUEST_CREDIT_MEMO: "request_credit_memo",
  ESCALATE: "escalate",
};

const REQUIRED_ROLE_TEXT: Record<DecisionCapability, string> = {
  approve_post: "Required role: finance_approver",
  short_pay: "Required role: finance_approver",
  request_credit_memo: "Required role: finance_approver",
  escalate: "Permitted roles: analyst, finance_approver, tenant_admin",
};

const ESCALATION_TARGETS = [
  "Finance controller",
  "Procurement review",
  "AP operations lead",
];

interface ConfirmedSnapshot {
  key: string;
  checkpointVersion: number;
  policyVersion: number;
}

function capabilityFor(decision: DecisionType): DecisionCapability {
  return DECISION_CAPABILITY[decision];
}

function defaultDecision(allowed: CapabilitySet): DecisionType | null {
  if (allowed.approve_post) {
    return "APPROVE_POST";
  }
  if (allowed.escalate) {
    return "ESCALATE";
  }
  if (allowed.short_pay) {
    return "SHORT_PAY";
  }
  if (allowed.request_credit_memo) {
    return "REQUEST_CREDIT_MEMO";
  }
  return null;
}

function decisionSubmitLabel(decision: DecisionType): string {
  switch (decision) {
    case "APPROVE_POST":
      return "Approve & Post to ERP";
    case "SHORT_PAY":
      return "Submit Short-Pay";
    case "REQUEST_CREDIT_MEMO":
      return "Request Credit Memo";
    case "ESCALATE":
      return "Escalate case";
  }
}

interface DecisionPanelProps {
  detail: CaseDetailResponse;
  tenantName: string;
  tenantShortCode: string;
  unresolvedIntent: UnresolvedDecisionIntent | null;
  decisionFeedback: DecisionFeedbackState | null;
  onSubmitDecision: (
    caseId: string,
    payload: CaseDecisionRequest,
    idempotencyKey: string,
  ) => void;
  onRetryDecision: (caseId: string) => void;
  onClearDecisionError: (caseId: string) => void;
  onReconcile: () => void;
}

function DecisionPanel({
  detail,
  tenantName,
  tenantShortCode,
  unresolvedIntent,
  decisionFeedback,
  onSubmitDecision,
  onRetryDecision,
  onClearDecisionError,
  onReconcile,
}: DecisionPanelProps) {
  const summary = detail.case_summary;
  const allowed = detail.allowed_actions;
  const lockReasons = detail.lock_reasons;
  const [decision, setDecision] = useState<DecisionType | null>(() =>
    defaultDecision(detail.allowed_actions),
  );
  const [note, setNote] = useState("");
  const [shortPayAmount, setShortPayAmount] = useState("");
  const [creditMemoAmount, setCreditMemoAmount] = useState("");
  const [escalationTarget, setEscalationTarget] = useState(ESCALATION_TARGETS[0]);
  const [confirmedSnapshot, setConfirmedSnapshot] = useState<ConfirmedSnapshot | null>(null);
  const [confirmationInvalidated, setConfirmationInvalidated] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [localSubmitError, setLocalSubmitError] = useState<SubmitErrorState | null>(null);
  const liveRegionRef = useRef<HTMLParagraphElement | null>(null);

  const receipt = decisionFeedback?.receipt ?? null;
  const submitError = decisionFeedback?.submitError ?? null;
  const displayedSubmitError = submitError ?? localSubmitError;
  const inFlight = unresolvedIntent?.status === "in_flight";

  const currentSnapshotKey = useMemo(() => caseSnapshotKey(detail), [detail]);
  const confirmationValid = confirmedSnapshot?.key === currentSnapshotKey;
  const previousSnapshotKeyRef = useRef(currentSnapshotKey);

  useEffect(() => {
    if (previousSnapshotKeyRef.current === currentSnapshotKey) {
      return;
    }
    previousSnapshotKeyRef.current = currentSnapshotKey;
    if (confirmedSnapshot !== null) {
      setConfirmedSnapshot(null);
      setConfirmationInvalidated(true);
    }
  }, [confirmedSnapshot, currentSnapshotKey]);

  const lastUnresolvedKeyRef = useRef<string | null>(unresolvedIntent?.idempotencyKey ?? null);
  useEffect(() => {
    const nextKey = unresolvedIntent?.idempotencyKey ?? null;
    if (lastUnresolvedKeyRef.current === nextKey) {
      return;
    }
    lastUnresolvedKeyRef.current = nextKey;
    if (nextKey !== null) {
      setConfirmedSnapshot(null);
    }
  }, [unresolvedIntent]);

  const lastReceiptRef = useRef<CaseDecisionResponse | null>(receipt);
  useEffect(() => {
    if (lastReceiptRef.current === receipt) {
      return;
    }
    lastReceiptRef.current = receipt;
    if (receipt === null) {
      return;
    }
    setConfirmedSnapshot(null);
    setConfirmationInvalidated(false);
    setNote("");
    setShortPayAmount("");
    setCreditMemoAmount("");
    setEscalationTarget(ESCALATION_TARGETS[0]);
    setFieldErrors({});
    setLocalSubmitError(null);
  }, [receipt]);

  const lastConflictErrorRef = useRef<SubmitErrorState | null>(null);
  useEffect(() => {
    if (submitError?.kind !== "conflict" || lastConflictErrorRef.current === submitError) {
      return;
    }
    lastConflictErrorRef.current = submitError;
    setConfirmedSnapshot(null);
    setConfirmationInvalidated(true);
  }, [submitError]);

  useEffect(() => {
    if (decision === null) {
      return;
    }
    if (!allowed[capabilityFor(decision)]) {
      if (confirmedSnapshot !== null) {
        setConfirmationInvalidated(true);
      }
      setDecision(null);
      setConfirmedSnapshot(null);
      setFieldErrors({});
    }
  }, [allowed, confirmedSnapshot, decision]);

  const clearError = (field: string) => {
    setFieldErrors((previous) => {
      if (!(field in previous)) {
        return previous;
      }
      const next = { ...previous };
      delete next[field];
      return next;
    });
  };

  const touchForm = (field?: string) => {
    setConfirmedSnapshot(null);
    if (field) {
      clearError(field);
    }
    if (submitError?.kind === "conflict") {
      onClearDecisionError(summary.id);
    }
    if (localSubmitError !== null) {
      setLocalSubmitError(null);
    }
  };

  const handleDecisionSelect = (nextDecision: DecisionType) => {
    if (inFlight || unresolvedIntent !== null) {
      return;
    }
    setDecision(nextDecision);
    setConfirmedSnapshot(null);
    setConfirmationInvalidated(false);
    setFieldErrors({});
    setLocalSubmitError(null);
    onClearDecisionError(summary.id);
  };

  const handleRetryOriginal = () => {
    if (!unresolvedIntent || unresolvedIntent.status !== "ambiguous" || inFlight) {
      return;
    }
    onRetryDecision(summary.id);
  };

  const handleCheckStatus = () => {
    if (inFlight) {
      return;
    }
    onReconcile();
  };

  const currentCapability = decision ? capabilityFor(decision) : null;
  const currentAllowed = currentCapability ? allowed[currentCapability] : false;

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (inFlight || unresolvedIntent !== null) {
      return;
    }
    if (!decision || !currentAllowed) {
      setLocalSubmitError({
        kind: "blocked",
        message: "No permitted decision action is available for this role and case state.",
      });
      return;
    }
    const errors: Record<string, string> = {};
    if (note.trim().length < 3) {
      errors.note = "Resolution note must be at least 3 characters.";
    }
    if (decision === "SHORT_PAY") {
      if (!isPositiveMoneyInput(shortPayAmount)) {
        errors.short_pay_amount =
          "Enter a positive decimal amount with up to 4 decimal places.";
      } else if (
        summary.matched_payable_total !== null &&
        isValidDecimalString(summary.matched_payable_total) &&
        compareDecimalStrings(shortPayAmount, summary.matched_payable_total) > 0
      ) {
        errors.short_pay_amount = `Short-pay amount exceeds eligible payable total (${formatDecimalString(summary.matched_payable_total)} ${summary.currency}).`;
      }
    }
    if (decision === "REQUEST_CREDIT_MEMO") {
      if (!isPositiveMoneyInput(creditMemoAmount)) {
        errors.credit_memo_amount =
          "Enter a positive decimal amount with up to 4 decimal places.";
      }
    }
    if (decision === "ESCALATE" && escalationTarget.trim() === "") {
      errors.escalation_target = "Select an escalation target.";
    }
    const snapshotForSubmit =
      confirmedSnapshot !== null && confirmedSnapshot.key === currentSnapshotKey
        ? confirmedSnapshot
        : null;
    if (!snapshotForSubmit) {
      errors.confirm = confirmationInvalidated
        ? "Case versions or evidence changed after review. Re-review and confirm before submitting."
        : "Confirm the decision summary before submitting.";
    }
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      return;
    }
    if (!snapshotForSubmit) {
      return;
    }
    setFieldErrors({});
    setLocalSubmitError(null);
    const payload: CaseDecisionRequest = {
      decision,
      note: note.trim(),
      expected_checkpoint_version: snapshotForSubmit.checkpointVersion,
      expected_policy_version: snapshotForSubmit.policyVersion,
      short_pay_amount: decision === "SHORT_PAY" ? shortPayAmount : null,
      credit_memo_amount: decision === "REQUEST_CREDIT_MEMO" ? creditMemoAmount : null,
      escalation_target: decision === "ESCALATE" ? escalationTarget : null,
    };
    const key = createDecisionIdempotencyKey();
    onSubmitDecision(summary.id, payload, key);
  };

  const anyAllowed = DECISION_OPTIONS.some((option) =>
    allowed[option.capability as DecisionCapability],
  );

  const matchedPayableDisplay = summary.matched_payable_total === null
    ? "MISSING_EVIDENCE"
    : `${formatDecimalString(summary.matched_payable_total)} ${summary.currency}`;
  const invoiceTotalDisplay = `${formatDecimalString(summary.invoice_total)} ${summary.currency}`;

  const summaryRows = useMemo(() => {
    if (!decision) {
      return [];
    }
    const rows: { label: string; value: string; mono?: boolean; amount?: boolean }[] = [
      { label: "Tenant", value: `${tenantName} (${tenantShortCode})` },
      { label: "Invoice", value: summary.external_invoice_id, mono: true },
      { label: "Decision", value: decisionLabel(decision) },
      { label: "Invoice total", value: invoiceTotalDisplay, amount: true },
      { label: "Matched payable total", value: matchedPayableDisplay, amount: true },
    ];
    if (decision === "APPROVE_POST") {
      rows.push({
        label: "Amount to post",
        value: `${invoiceTotalDisplay} (balanced against matched payable ${matchedPayableDisplay})`,
        amount: true,
      });
      rows.push({
        label: "ERP destination",
        value: "Legacy ERP tenant-scoped invoice posting; success requires persisted ERP acknowledgement.",
      });
    } else if (decision === "SHORT_PAY") {
      rows.push({
        label: "Short-pay amount",
        value:
          shortPayAmount === ""
            ? "Not entered"
            : `${formatDecimalString(shortPayAmount)} ${summary.currency}`,
        amount: shortPayAmount !== "",
      });
      rows.push({
        label: "Eligible outstanding balance",
        value: matchedPayableDisplay,
        amount: true,
      });
      rows.push({
        label: "ERP destination",
        value: "Legacy ERP tenant-scoped short-pay posting; success requires persisted ERP acknowledgement.",
      });
    } else if (decision === "REQUEST_CREDIT_MEMO") {
      rows.push({
        label: "Requested credit memo",
        value:
          creditMemoAmount === ""
            ? "Not entered"
            : `${formatDecimalString(creditMemoAmount)} ${summary.currency}`,
        amount: creditMemoAmount !== "",
      });
      rows.push({
        label: "Acknowledgement",
        value: "Requested acknowledgement only — never implies vendor issuance.",
      });
      rows.push({
        label: "ERP destination",
        value: "Legacy ERP tenant-scoped credit memo request; success requires persisted ERP acknowledgement.",
      });
    } else {
      rows.push({ label: "Escalation target", value: escalationTarget });
      rows.push({ label: "Financial posting", value: "None — escalation only, no ERP posting." });
    }
    rows.push({
      label: "Versions",
      value: `Policy v${summary.policy_version} · Checkpoint v${summary.checkpoint_version}`,
      mono: true,
    });
    return rows;
  }, [
    decision,
    escalationTarget,
    creditMemoAmount,
    shortPayAmount,
    invoiceTotalDisplay,
    matchedPayableDisplay,
    summary.checkpoint_version,
    summary.external_invoice_id,
    summary.policy_version,
    summary.currency,
    tenantName,
    tenantShortCode,
  ]);

  return (
    <div className="decision-form">
      <p ref={liveRegionRef} className="visually-hidden" role="status" aria-live="polite">
        {inFlight
          ? "Decision submission in progress"
          : receipt
            ? `Decision recorded: ${decisionOutcomeLabel(receipt.decision_outcome)}`
            : ""}
      </p>

      {receipt ? (
        <div className="receipt-box" role="status">
          <div className="row-between">
            <strong>Decision receipt</strong>
            <span className="badge badge-verified">
              <Check size={14} aria-hidden="true" />
              {decisionOutcomeLabel(receipt.decision_outcome)}
            </span>
          </div>
          <dl className="receipt-grid">
            <dt>Outcome</dt>
            <dd>{decisionOutcomeLabel(receipt.decision_outcome)}</dd>
            <dt>Case status</dt>
            <dd className="mono">{receipt.status}</dd>
            <dt>Idempotency</dt>
            <dd>
              {idempotencyOutcomeLabel(receipt.idempotency_outcome)}{" "}
              <span className="mono break-anywhere">({receipt.idempotency_key})</span>
            </dd>
            <dt>ERP posting ID</dt>
            <dd className="mono break-anywhere">{receipt.erp_posting_id ?? "None"}</dd>
            <dt>Approvals</dt>
            <dd>
              {receipt.approvals_received.length} of {receipt.required_approvals}
              {receipt.decision_outcome === "AWAITING_SECOND_APPROVER"
                ? " — awaiting second approver"
                : ""}
            </dd>
            <dt>Audit event ID</dt>
            <dd className="mono break-anywhere">{receipt.audit_event_id}</dd>
          </dl>
        </div>
      ) : null}

      {unresolvedIntent ? (
        <div className="banner banner-blocked" role="alert">
          <TriangleExclamationPoint size={16} aria-hidden="true" />
          <div className="banner-body">
            {unresolvedIntent.status === "in_flight" ? (
              <>
                <strong>Decision submission in flight — editing and new keys locked until settled</strong>
                <span className="break-anywhere">
                  Preserved X-Idempotency-Key:{" "}
                  <span className="mono">{unresolvedIntent.idempotencyKey}</span>
                </span>
                <span className="small break-anywhere">
                  Decision: {decisionLabel(unresolvedIntent.decision)} · Policy v
                  {unresolvedIntent.expectedPolicyVersion} · Checkpoint v
                  {unresolvedIntent.expectedCheckpointVersion}
                </span>
                <span className="small muted">
                  Started at: {formatTimestampWithUtc(unresolvedIntent.startedAt)}. Closing the
                  drawer or switching cases does not cancel this locked submission.
                </span>
                <div className="row">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    icon={RotateCcw}
                    onClick={handleRetryOriginal}
                    disabled
                  >
                    Retry exact original submission
                  </Button>
                  <Button
                    type="button"
                    variant="quiet"
                    size="sm"
                    icon={RefreshCw}
                    onClick={handleCheckStatus}
                    disabled
                  >
                    Reconcile / Check status
                  </Button>
                </div>
              </>
            ) : (
              <>
                <strong>Unresolved decision submission; reconcile before starting a new intent</strong>
                <span className="break-anywhere">
                  Preserved X-Idempotency-Key:{" "}
                  <span className="mono">{unresolvedIntent.idempotencyKey}</span>
                </span>
                <span className="small break-anywhere">
                  Decision: {decisionLabel(unresolvedIntent.decision)} · Policy v
                  {unresolvedIntent.expectedPolicyVersion} · Checkpoint v
                  {unresolvedIntent.expectedCheckpointVersion}
                </span>
                <span className="small break-anywhere">
                  Original error code:{" "}
                  <span className="mono">{unresolvedIntent.originalErrorCode ?? "UNKNOWN"}</span>{" "}
                  · Correlation:{" "}
                  <span className="mono">
                    {unresolvedIntent.originalCorrelationId || "Not supplied"}
                  </span>
                </span>
                {unresolvedIntent.originalErrorMessage ? (
                  <span className="break-anywhere">
                    Original error: {unresolvedIntent.originalErrorMessage}
                  </span>
                ) : null}
                {unresolvedIntent.originalErrorDetail ? (
                  <span className="small muted break-anywhere">
                    Detail: {unresolvedIntent.originalErrorDetail}
                  </span>
                ) : null}
                <span className="small muted">
                  Failed at:{" "}
                  {unresolvedIntent.failedAt
                    ? formatTimestampWithUtc(unresolvedIntent.failedAt)
                    : "Not recorded"}
                  . Decision editing is locked until the exact key settles via a valid retry
                  receipt, a definitive rejection, or a fresh ACCEPTED or FAILED decision-scope
                  audit record—or, when no in-flight or stale-conflict ambiguity was observed,
                  until the case reaches terminal status after both a fresh post-attempt case
                  reload and a fresh post-attempt audit reload (when audit access is permitted) or
                  after a fresh post-attempt case reload (when audit access is not permitted). A
                  merely advanced checkpoint never unlocks this form.
                </span>
                {unresolvedIntent.seenInFlightConflict ? (
                  <span className="small muted break-anywhere">
                    An IDEMPOTENCY_IN_FLIGHT conflict was observed for this key. Only an
                    authoritative ACCEPTED or FAILED decision-scope audit record for this exact
                    key (or a definitive exact-key retry outcome) clears this lock.
                  </span>
                ) : null}
                {unresolvedIntent.seenStaleConflict ? (
                  <span className="small muted break-anywhere">
                    A STALE_CASE_CONFLICT was observed for this key. Only an authoritative
                    ACCEPTED or FAILED decision-scope audit record for this exact key (or a
                    definitive exact-key retry outcome) clears this lock.
                  </span>
                ) : null}
                {unresolvedIntent.lastRetryErrorCode ? (
                  <span className="small muted break-anywhere">
                    Latest retry outcome: code{" "}
                    <span className="mono">{unresolvedIntent.lastRetryErrorCode}</span> ·
                    correlation{" "}
                    <span className="mono">
                      {unresolvedIntent.lastRetryCorrelationId || "Not supplied"}
                    </span>{" "}
                    · at{" "}
                    {unresolvedIntent.lastRetryAt
                      ? formatTimestampWithUtc(unresolvedIntent.lastRetryAt)
                      : "Not recorded"}
                    {unresolvedIntent.lastRetryErrorMessage
                      ? ` · ${unresolvedIntent.lastRetryErrorMessage}`
                      : ""}
                    {unresolvedIntent.lastRetryErrorDetail
                      ? ` · ${unresolvedIntent.lastRetryErrorDetail}`
                      : ""}
                  </span>
                ) : null}
                <div className="row">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    icon={RotateCcw}
                    onClick={handleRetryOriginal}
                    disabled={inFlight}
                  >
                    Retry exact original submission
                  </Button>
                  <Button
                    type="button"
                    variant="quiet"
                    size="sm"
                    icon={RefreshCw}
                    onClick={handleCheckStatus}
                    disabled={inFlight}
                  >
                    Reconcile / Check status
                  </Button>
                </div>
              </>
            )}
          </div>
        </div>
      ) : null}

      {displayedSubmitError ? (
        <div
          className={`banner ${
            displayedSubmitError.kind === "blocked" || displayedSubmitError.kind === "conflict"
              ? "banner-blocked"
              : "banner-review"
          }`}
          role="alert"
        >
          <TriangleExclamationPoint size={16} aria-hidden="true" />
          <div className="banner-body">
            <strong>{displayedSubmitError.message}</strong>
            {displayedSubmitError.detail ? (
              <span className="break-anywhere">{displayedSubmitError.detail}</span>
            ) : null}
            {displayedSubmitError.idempotencyKey ? (
              <span className="small break-anywhere">
                Existing key: <span className="mono">{displayedSubmitError.idempotencyKey}</span>
              </span>
            ) : null}
            {displayedSubmitError.code ? (
              <span className="small muted">
                Code: <span className="mono">{displayedSubmitError.code}</span>
                {displayedSubmitError.correlationId ? (
                  <>
                    {" "}
                    · Correlation:{" "}
                    <span className="mono">{displayedSubmitError.correlationId}</span>
                  </>
                ) : null}
              </span>
            ) : null}
          </div>
        </div>
      ) : null}

      <div className="approval-summary">
        <strong>
          Approvals: {summary.approvals_received.length} of {summary.required_approvals}
        </strong>
        {summary.approvals_received.length < summary.required_approvals ? (
          <span className="small muted">
            {summary.required_approvals > 1
              ? "Awaiting additional approver; the same identity cannot approve twice."
              : "Awaiting approval."}
          </span>
        ) : (
          <span className="small muted">Required approvals recorded.</span>
        )}
        {summary.approvals_received.length > 0 ? (
          <ul>
            {summary.approvals_received.map((approval, index) => (
              <li key={`${approval.actor_sub}-${index}`} className="small break-anywhere">
                <span className="mono">{approval.actor_sub}</span> · {approval.decision} ·{" "}
                {approval.currency}
                {approval.payable_amount !== null
                  ? ` · payable ${formatDecimalString(approval.payable_amount)} ${approval.currency}`
                  : ""}
                {approval.credit_memo_amount !== null
                  ? ` · credit memo ${formatDecimalString(approval.credit_memo_amount)} ${approval.currency}`
                  : ""}
              </li>
            ))}
          </ul>
        ) : (
          <span className="small muted">No approvals recorded yet.</span>
        )}
      </div>

      {!anyAllowed ? (
        <div className="banner banner-review" role="status">
          <Lock size={16} aria-hidden="true" />
          <div className="banner-body">
            <strong>No permitted decision actions for this role and case state.</strong>
            <span className="small">
              Locked actions and server reasons are listed below.
            </span>
          </div>
        </div>
      ) : null}

      <fieldset className="fieldset-reset decision-options">
        <legend className="field-label">Decision</legend>
        {DECISION_OPTIONS.map((option) => {
          const id = option.id as DecisionType;
          const capability = option.capability as DecisionCapability;
          const optionAllowed = allowed[capability];
          const selected = decision === id;
          const reason = lockReasons[capability] ?? "Not permitted for this role and case state";
          const inputId = `decision-option-${id}`;
          return (
            <label
              key={id}
              htmlFor={inputId}
              className={`decision-option${selected && optionAllowed ? " decision-option-selected" : ""}${
                optionAllowed ? "" : " decision-option-locked"
              }`}
            >
              <input
                id={inputId}
                type="radio"
                name={`decision-${summary.id}`}
                value={id}
                checked={selected}
                disabled={!optionAllowed || inFlight || unresolvedIntent !== null}
                onChange={() => handleDecisionSelect(id)}
              />
              <span className="decision-option-body">
                <span className="decision-option-title-row">
                  <span className="decision-option-title">{option.label}</span>
                  {selected && optionAllowed ? (
                    <span className="decision-selected-tag">
                      <Check size={14} aria-hidden="true" />
                      Selected
                    </span>
                  ) : null}
                </span>
                {optionAllowed ? null : (
                  <>
                    <span className="decision-lock">
                      <Lock size={14} aria-hidden="true" className="tone-blocked" />
                      <span>
                        Locked: {reason} · {REQUIRED_ROLE_TEXT[capability]}
                      </span>
                    </span>
                  </>
                )}
              </span>
            </label>
          );
        })}
      </fieldset>

      {confirmationInvalidated && !confirmationValid ? (
        <p id="decision-confirm-invalidated" className="field-error" role="status">
          <TriangleExclamationPoint size={12} aria-hidden="true" />
          {"Case versions or evidence changed after review. Re-review and confirm before submitting."}
        </p>
      ) : null}

      {decision && currentAllowed ? (
        <form className="decision-form" onSubmit={handleSubmit} noValidate>
          <fieldset
            className="fieldset-reset stack stack-lg"
            disabled={inFlight || unresolvedIntent !== null}
          >
            <legend className="visually-hidden">Decision details</legend>
            <div>
              <label className="field-label" htmlFor="decision-note">
                Resolution note
              </label>
              <textarea
                id="decision-note"
                className="field-input"
                value={note}
                aria-invalid={fieldErrors.note ? "true" : undefined}
                aria-describedby={fieldErrors.note ? "decision-note-error" : "decision-note-hint"}
                onChange={(event) => {
                  setNote(event.target.value);
                  touchForm("note");
                }}
              />
              <p id="decision-note-hint" className="field-hint">
                Minimum 3 characters. Recorded in the append-only audit log.
              </p>
              {fieldErrors.note ? (
                <p id="decision-note-error" className="field-error">
                  <TriangleExclamationPoint size={12} aria-hidden="true" />
                  {fieldErrors.note}
                </p>
              ) : null}
            </div>

            {decision === "SHORT_PAY" ? (
              <div>
                <label className="field-label" htmlFor="short-pay-amount">
                  Short-pay amount ({summary.currency})
                </label>
                <input
                  id="short-pay-amount"
                  className="field-input field-input-mono"
                  type="text"
                  inputMode="decimal"
                  autoComplete="off"
                  value={shortPayAmount}
                  aria-invalid={fieldErrors.short_pay_amount ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.short_pay_amount
                      ? "short-pay-amount-error"
                      : "short-pay-amount-hint"
                  }
                  onChange={(event) => {
                    setShortPayAmount(event.target.value);
                    touchForm("short_pay_amount");
                  }}
                />
                <p id="short-pay-amount-hint" className="field-hint">
                  Positive decimal, up to 4 decimal places, not exceeding eligible outstanding
                  balance ({matchedPayableDisplay}). Disputed remainder stays explicit.
                </p>
                {fieldErrors.short_pay_amount ? (
                  <p id="short-pay-amount-error" className="field-error">
                    <TriangleExclamationPoint size={12} aria-hidden="true" />
                    {fieldErrors.short_pay_amount}
                  </p>
                ) : null}
              </div>
            ) : null}

            {decision === "REQUEST_CREDIT_MEMO" ? (
              <div>
                <label className="field-label" htmlFor="credit-memo-amount">
                  Requested credit memo amount ({summary.currency})
                </label>
                <input
                  id="credit-memo-amount"
                  className="field-input field-input-mono"
                  type="text"
                  inputMode="decimal"
                  autoComplete="off"
                  value={creditMemoAmount}
                  aria-invalid={fieldErrors.credit_memo_amount ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.credit_memo_amount
                      ? "credit-memo-amount-error"
                      : "credit-memo-amount-hint"
                  }
                  onChange={(event) => {
                    setCreditMemoAmount(event.target.value);
                    touchForm("credit_memo_amount");
                  }}
                />
                <p id="credit-memo-amount-hint" className="field-hint">
                  Positive decimal, up to 4 decimal places. Requests vendor acknowledgement only;
                  never implies vendor issuance.
                </p>
                {fieldErrors.credit_memo_amount ? (
                  <p id="credit-memo-amount-error" className="field-error">
                    <TriangleExclamationPoint size={12} aria-hidden="true" />
                    {fieldErrors.credit_memo_amount}
                  </p>
                ) : null}
              </div>
            ) : null}

            {decision === "ESCALATE" ? (
              <div>
                <label className="field-label" htmlFor="escalation-target">
                  Escalation target
                </label>
                <select
                  id="escalation-target"
                  className="field-input"
                  value={escalationTarget}
                  aria-invalid={fieldErrors.escalation_target ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.escalation_target
                      ? "escalation-target-error"
                      : "escalation-target-hint"
                  }
                  onChange={(event) => {
                    setEscalationTarget(event.target.value);
                    touchForm("escalation_target");
                  }}
                >
                  {ESCALATION_TARGETS.map((target) => (
                    <option key={target} value={target}>
                      {target}
                    </option>
                  ))}
                </select>
                <p id="escalation-target-hint" className="field-hint">
                  Escalation records a manual review handoff without any financial ERP posting.
                </p>
                {fieldErrors.escalation_target ? (
                  <p id="escalation-target-error" className="field-error">
                    <TriangleExclamationPoint size={12} aria-hidden="true" />
                    {fieldErrors.escalation_target}
                  </p>
                ) : null}
              </div>
            ) : null}

            <div className="confirmation-box" role="group" aria-labelledby="decision-confirm-heading">
              <h3 id="decision-confirm-heading">Confirmation summary</h3>
              <dl className="confirm-grid">
                {summaryRows.map((row) => (
                  <div key={row.label} style={{ display: "contents" }}>
                    <dt>{row.label}</dt>
                    <dd
                      className={
                        row.mono ? "mono tabular" : row.amount ? "amount tabular" : undefined
                      }
                    >
                      {row.value}
                    </dd>
                  </div>
                ))}
              </dl>
              <label className="checkbox-row" htmlFor="decision-confirm">
                <input
                  id="decision-confirm"
                  type="checkbox"
                  checked={confirmationValid}
                  aria-invalid={fieldErrors.confirm ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.confirm
                      ? "decision-confirm-error"
                      : confirmationInvalidated
                        ? "decision-confirm-invalidated"
                        : undefined
                  }
                  onChange={(event) => {
                    if (event.target.checked) {
                      setConfirmedSnapshot({
                        key: currentSnapshotKey,
                        checkpointVersion: summary.checkpoint_version,
                        policyVersion: summary.policy_version,
                      });
                      setConfirmationInvalidated(false);
                    } else {
                      setConfirmedSnapshot(null);
                    }
                    clearError("confirm");
                  }}
                />
                <span>
                  I confirm {decisionLabel(decision)} for invoice {summary.external_invoice_id} (
                  {summary.currency}) under policy v{summary.policy_version} and checkpoint v
                  {summary.checkpoint_version}.
                </span>
              </label>
              {fieldErrors.confirm ? (
                <p id="decision-confirm-error" className="field-error">
                  <TriangleExclamationPoint size={12} aria-hidden="true" />
                  {fieldErrors.confirm}
                </p>
              ) : null}
            </div>

            <Button
              type="submit"
              variant={decision === "APPROVE_POST" ? "primary" : "secondary"}
              size="lg"
              block
              icon={decision === "APPROVE_POST" ? Check : ArrowRight}
              busy={inFlight}
              disabled={inFlight || unresolvedIntent !== null}
            >
              {inFlight ? "Submitting decision..." : decisionSubmitLabel(decision)}
            </Button>
            <p className="small muted">
              One in-flight submission per intent with a stable X-Idempotency-Key. Policy,
              checkpoint, RBAC, scan and dual-approval gates remain authoritative on the server.
            </p>
          </fieldset>
        </form>
      ) : (
        <p className="small muted">
          Select a permitted decision to view its confirmation summary and submit.
        </p>
      )}
    </div>
  );
}

interface ActionsAsideProps {
  api: ApiClient;
  detail: CaseDetailResponse;
  tenantName: string;
  contextEpoch: number;
  contextSignal: AbortSignal;
  isContextCurrent: (epoch: number, signal?: AbortSignal) => boolean;
  refreshToken: number;
  caseDetailLoadedRefreshToken: number;
  unresolvedIntent: UnresolvedDecisionIntent | null;
  decisionFeedback: DecisionFeedbackState | null;
  onSubmitDecision: (
    caseId: string,
    payload: CaseDecisionRequest,
    idempotencyKey: string,
  ) => void;
  onRetryDecision: (caseId: string) => void;
  onClearDecisionError: (caseId: string) => void;
  onClearUnresolvedIntent: () => void;
  onCaseChanged: () => void;
  showHeading?: boolean;
}

export function ActionsAside({
  api,
  detail,
  tenantName,
  contextEpoch,
  contextSignal,
  isContextCurrent,
  refreshToken,
  caseDetailLoadedRefreshToken,
  unresolvedIntent,
  decisionFeedback,
  onSubmitDecision,
  onRetryDecision,
  onClearDecisionError,
  onClearUnresolvedIntent,
  onCaseChanged,
  showHeading = true,
}: ActionsAsideProps) {
  const [activeTab, setActiveTab] = useState<"decision" | "audit" | "idempotency">("decision");
  const [auditData, setAuditData] = useState<CaseAuditResponse | null>(null);
  const [auditLoadedCaseId, setAuditLoadedCaseId] = useState<string | null>(null);
  const [auditLoadedRefreshToken, setAuditLoadedRefreshToken] = useState(-1);
  const [auditLoading, setAuditLoading] = useState(false);
  const [auditError, setAuditError] = useState<string | null>(null);
  const [auditNonce, setAuditNonce] = useState(0);
  const [copyAnnouncement, setCopyAnnouncement] = useState("");

  const summary = detail.case_summary;
  const canReadAudit = detail.allowed_actions.read_audit;

  useEffect(() => {
    if (!canReadAudit) {
      setAuditLoadedRefreshToken(-1);
      setAuditData(null);
      setAuditLoadedCaseId(null);
      setAuditLoading(false);
      setAuditError(null);
      return;
    }
    let active = true;
    const epoch = contextEpoch;
    const linked = createLinkedAbort(contextSignal);
    const requestCaseId = summary.id;
    const requestRefreshToken = refreshToken;
    setAuditLoadedRefreshToken(-1);
    setAuditData(null);
    setAuditLoadedCaseId(null);
    setAuditLoading(true);
    setAuditError(null);
    api
      .getCaseAudit(requestCaseId, { signal: linked.controller.signal })
      .then((response) => {
        if (!active || !isContextCurrent(epoch, linked.controller.signal)) {
          return;
        }
        setAuditData(response);
        setAuditLoadedCaseId(requestCaseId);
        setAuditLoadedRefreshToken(requestRefreshToken);
        setAuditLoading(false);
      })
      .catch((caught: unknown) => {
        if (!active || isRequestAborted(caught) || !isContextCurrent(epoch, linked.controller.signal)) {
          return;
        }
        setAuditLoadedRefreshToken(-1);
        setAuditLoading(false);
        setAuditLoadedCaseId(null);
        if (caught instanceof ApiError) {
          const detailText = apiErrorDetailText(caught.body.detail);
          setAuditError(
            `${caught.body.message}${detailText ? ` ${detailText}` : ""}${
              caught.body.correlation_id ? ` (correlation ${caught.body.correlation_id})` : ""
            }`,
          );
        } else {
          setAuditError("Audit and idempotency records could not be loaded.");
        }
      });
    return () => {
      active = false;
      linked.controller.abort();
      linked.cleanup();
    };
  }, [api, auditNonce, canReadAudit, contextEpoch, contextSignal, isContextCurrent, refreshToken, summary.id]);

  useEffect(() => {
    if (!unresolvedIntent) {
      return;
    }
    const auditFreshForIntent =
      canReadAudit &&
      auditData !== null &&
      auditLoadedCaseId === summary.id &&
      !auditLoading &&
      auditError === null &&
      auditLoadedRefreshToken >= unresolvedIntent.minReconcileRefreshToken;
    const caseDetailFreshForIntent =
      caseDetailLoadedRefreshToken >= unresolvedIntent.minReconcileRefreshToken;
    if (
      shouldClearUnresolvedIntent({
        intent: unresolvedIntent,
        caseId: summary.id,
        caseStatus: summary.status,
        auditRecords: auditData?.idempotency_records ?? [],
        canReadAudit,
        auditFreshForIntent,
        caseDetailFreshForIntent,
      })
    ) {
      onClearUnresolvedIntent();
    }
  }, [
    auditData,
    auditError,
    auditLoadedCaseId,
    auditLoadedRefreshToken,
    auditLoading,
    canReadAudit,
    caseDetailLoadedRefreshToken,
    onClearUnresolvedIntent,
    summary.id,
    summary.status,
    unresolvedIntent,
  ]);

  const handleReconcileRequested = useCallback(() => {
    setAuditNonce((value) => value + 1);
    onCaseChanged();
  }, [onCaseChanged]);

  const reloadAudit = () => {
    setAuditNonce((value) => value + 1);
  };

  const handleCopyKey = async (key: string) => {
    try {
      if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
        throw new Error("Clipboard unavailable");
      }
      await navigator.clipboard.writeText(key);
      setCopyAnnouncement(`Copied idempotency key ${key}`);
    } catch {
      setCopyAnnouncement("Copy failed; select the key text to copy manually.");
    }
  };

  const auditEvents = useMemo(
    () => [...(auditData?.audit_events ?? [])].sort((a, b) => a.seq_id - b.seq_id),
    [auditData],
  );
  const idempotencyRecords = auditData?.idempotency_records ?? [];

  const auditBody = !canReadAudit ? (
    <div className="banner banner-review" role="status">
      <Lock size={16} aria-hidden="true" />
      <div className="banner-body">
        <strong>Audit read permission required</strong>
        <span className="small">
          Current role cannot read append-only audit history for this case.
        </span>
      </div>
    </div>
  ) : auditLoading ? (
    <div className="skeleton-inline" aria-hidden="true">
      <div className="skeleton-line" />
      <div className="skeleton-line" />
      <div className="skeleton-line" />
    </div>
  ) : auditError ? (
    <div className="banner banner-blocked" role="alert">
      <TriangleExclamationPoint size={16} aria-hidden="true" />
      <div className="banner-body">
        <strong>Audit fetch failed (separate from any decision receipt)</strong>
        <span className="break-anywhere">{auditError}</span>
        <div>
          <Button
            type="button"
            variant="quiet"
            size="sm"
            icon={RefreshCw}
            onClick={reloadAudit}
          >
            Retry audit
          </Button>
        </div>
      </div>
    </div>
  ) : auditEvents.length === 0 ? (
    <div className="empty-state">
      <h3>No audit events recorded yet</h3>
      <p className="small muted">Append-only audit events will appear here once recorded.</p>
    </div>
  ) : (
    <ul className="record-list">
      {auditEvents.map((event) => (
        <li key={event.event_id} className="audit-event">
          <div className="audit-event-head">
            <span className="mono small muted tabular">#{event.seq_id}</span>
            <span className="audit-action">{event.action}</span>
          </div>
          <div className="small muted break-anywhere">
            {formatTimestampWithUtc(event.created_at)}
          </div>
          <div className="small break-anywhere">
            <span className="mono">{event.actor_sub}</span> · role{" "}
            <span className="mono">{event.actor_role}</span>
          </div>
          <p className="small break-anywhere">{event.reason}</p>
          <dl className="provenance-grid">
            <dt>Policy version</dt>
            <dd className="mono">
              {event.policy_version === null ? "Not supplied" : `v${event.policy_version}`}
            </dd>
            <dt>Checkpoint ref</dt>
            <dd className="mono break-anywhere">{event.checkpoint_ref ?? "Not supplied"}</dd>
            <dt>Idempotency key</dt>
            <dd className="mono break-anywhere">{event.idempotency_key ?? "Not supplied"}</dd>
            <dt>ERP posting ID</dt>
            <dd className="mono break-anywhere">{event.erp_posting_id ?? "Not supplied"}</dd>
          </dl>
          {event.before_state !== null ? (
            <div>
              <div className="small muted">Before state</div>
              <pre className="json-block">{safePrettyJson(event.before_state)}</pre>
            </div>
          ) : null}
          {event.after_state !== null ? (
            <div>
              <div className="small muted">After state</div>
              <pre className="json-block">{safePrettyJson(event.after_state)}</pre>
            </div>
          ) : null}
          <div className="hash-text">Previous hash: {event.prev_hash}</div>
          <div className="hash-text">Event hash: {event.event_hash}</div>
        </li>
      ))}
    </ul>
  );

  const idempotencyBody = !canReadAudit ? (
    <div className="banner banner-review" role="status">
      <Lock size={16} aria-hidden="true" />
      <div className="banner-body">
        <strong>Audit read permission required</strong>
        <span className="small">Idempotency records require audit-read permission.</span>
      </div>
    </div>
  ) : auditLoading ? (
    <div className="skeleton-inline" aria-hidden="true">
      <div className="skeleton-line" />
      <div className="skeleton-line" />
    </div>
  ) : auditError ? (
    <div className="banner banner-blocked" role="alert">
      <TriangleExclamationPoint size={16} aria-hidden="true" />
      <div className="banner-body">
        <strong>Idempotency fetch failed</strong>
        <span className="break-anywhere">{auditError}</span>
        <div>
          <Button
            type="button"
            variant="quiet"
            size="sm"
            icon={RefreshCw}
            onClick={reloadAudit}
          >
            Retry records
          </Button>
        </div>
      </div>
    </div>
  ) : idempotencyRecords.length === 0 ? (
    <div className="empty-state">
      <h3>No idempotency records yet</h3>
      <p className="small muted">
        Decision, webhook, simulator and ERP write intents appear here with their outcomes and
        attempt generation.
      </p>
    </div>
  ) : (
    <ul className="record-list">
      {idempotencyRecords.map((record) => (
        <li key={record.id} className="audit-event">
          <div className="row-between">
            <IdempotencyOutcomeBadge outcome={record.outcome} />
            <span className="small muted mono">gen {record.attempt_generation}</span>
          </div>
          <div className="small muted mono break-anywhere">scope: {record.scope}</div>
          <div className="key-row">
            <span className="key-code">{record.idempotency_key}</span>
            <button
              type="button"
              className="btn btn-quiet btn-small"
              aria-label={`Copy idempotency key ${record.idempotency_key}`}
              onClick={() => void handleCopyKey(record.idempotency_key)}
            >
              <Copy size={14} aria-hidden="true" />
              Copy key
            </button>
          </div>
          <dl className="provenance-grid">
            <dt>Outcome</dt>
            <dd>{idempotencyOutcomeLabel(record.outcome)}</dd>
            <dt>Generation</dt>
            <dd className="mono tabular">{formatInteger(record.attempt_generation)}</dd>
            <dt>Request hash prefix</dt>
            <dd className="mono">{hashPrefix(record.request_hash, 12)}</dd>
            <dt>ERP posting ID</dt>
            <dd className="mono break-anywhere">{record.erp_posting_id ?? "None"}</dd>
            <dt>Updated</dt>
            <dd>{formatTimestampWithUtc(record.updated_at)}</dd>
          </dl>
        </li>
      ))}
    </ul>
  );

  return (
    <div className="aside-panel" aria-label="Actions and audit">
      {showHeading ? (
        <div className="section-heading-row">
          <h2 id="actions-aside-heading" tabIndex={-1}>
            Actions &amp; audit
          </h2>
          <span className="small muted">Server-authoritative RBAC</span>
        </div>
      ) : null}
      <Tabs
        idPrefix="actions"
        ariaLabel="Case action and audit tabs"
        keepMounted
        activeId={activeTab}
        onChange={(id) =>
          setActiveTab(id === "audit" ? "audit" : id === "idempotency" ? "idempotency" : "decision")
        }
        tabs={[
          {
            id: "decision",
            label: "Decision",
            content: (
              <DecisionPanel
                key={summary.id}
                detail={detail}
                tenantName={tenantName}
                tenantShortCode={detail.tenant_short_code}
                unresolvedIntent={unresolvedIntent}
                decisionFeedback={decisionFeedback}
                onSubmitDecision={onSubmitDecision}
                onRetryDecision={onRetryDecision}
                onClearDecisionError={onClearDecisionError}
                onReconcile={handleReconcileRequested}
              />
            ),
          },
          {
            id: "audit",
            label: "Audit",
            count: auditData ? auditData.audit_events.length : undefined,
            content: auditBody,
          },
          {
            id: "idempotency",
            label: "Idempotency",
            count: auditData ? auditData.idempotency_records.length : undefined,
            content: (
              <div className="stack stack-lg">
                <p className="small muted" role="status" aria-live="polite">
                  {copyAnnouncement}
                </p>
                {idempotencyBody}
              </div>
            ),
          },
        ]}
      />
      <div className="stack">
        <h3>Append-only audit &amp; idempotency</h3>
        <p className="small muted">
          Audit records are server-sequenced and append-only; this workbench exposes no edit or
          delete controls and never asserts cryptographic immutability beyond supplied hashes.
        </p>
        <div className="row">
          <ScrollText size={14} aria-hidden="true" />
          <span className="small muted">
            Audit history is fetched independently from any decision receipt.
          </span>
        </div>
      </div>
    </div>
  );
}
