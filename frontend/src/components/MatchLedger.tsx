import { useId, useRef, type KeyboardEvent as ReactKeyboardEvent } from "react";
import {
  Check,
  FileText,
  Info,
  Pause,
  ShieldExclamationPoint,
  TriangleExclamationPoint,
} from "lucide-react";
import type { CaseDetailResponse, CaseStatus, LedgerLineResponse } from "../api/types";
import {
  compareDecimalStrings,
  formatDecimalString,
  formatSignedDecimalString,
  isValidDecimalString,
} from "../lib/decimal";
import { caseStatusTone, injectionStatusTone } from "../lib/format";
import { CaseStatusIcon } from "./StatusBadge";
import "./MatchLedger.css";

interface MatchLedgerProps {
  detail: CaseDetailResponse;
  selectedLineId: string | null;
  onSelectLine: (lineId: string) => void;
  onOpenCitation: (line: LedgerLineResponse, origin?: HTMLButtonElement | null) => void;
}

const CASE_STATUS_LABELS: Record<CaseStatus, string> = {
  HITL_PAUSED: "Needs review",
  AUTO_APPROVED: "Auto-approved",
  APPROVED_POSTED: "Approved & posted",
  POLICY_BLOCKED: "Policy blocked",
  ESCALATED: "Escalated",
  RESOLVED_SHORT_PAY: "Short-pay resolved",
  RESOLVED_CREDIT_MEMO: "Credit memo resolved",
};

const PAUSE_REASON_LABELS: Record<string, string> = {
  PARTIAL_DELIVERY_VARIANCE: "Partial delivery variance",
  PRICE_UNDERBILL_REVIEW: "Price underbill review",
  PRICE_VARIANCE: "Price variance",
  PRICE_OVERBILL: "Price overbill",
  UNKNOWN_OUTCOME: "ERP outcome unknown",
  RECONCILE_UNKNOWN: "ERP reconciliation required",
  MISSING_EVIDENCE: "Missing evidence",
  PROMPT_INJECTION_QUARANTINE: "Quarantined email",
  INJECTION_QUARANTINED: "Quarantined email",
  SCAN_UNAVAILABLE: "Email scan unavailable",
  POLICY_THRESHOLD: "Policy threshold exceeded",
  DUPLICATE_WEBHOOK: "Duplicate webhook",
};

const VARIANCE_BASIS_LABELS: Record<string, string> = {
  INVOICE_VS_RECEIPT: "Invoice vs. receipt",
  INVOICE_VS_PO: "Invoice vs. PO",
  INVOICE_VS_MATCHED: "Invoice vs. matched payable",
  MISSING_EVIDENCE: "Unavailable (missing evidence)",
  NOT_APPLICABLE: "Not applicable",
};

const VERDICT_LABELS: Record<string, string> = {
  PARTIAL_DELIVERY: "Partial delivery",
  MATCHED: "Matched",
  EXACT_MATCH: "Exact match",
  PRICE_VARIANCE: "Price variance",
  PRICE_OVERBILL: "Price overbill",
  PRICE_UNDERBILL: "Price underbill",
  QTY_VARIANCE: "Quantity variance",
  MISSING_EVIDENCE: "Missing evidence",
  NO_RECEIPT: "Receipt unavailable",
  NO_PO: "PO unavailable",
  NOT_APPLICABLE: "Not applicable",
  VARIANCE: "Variance",
};

const EVIDENCE_STATUS_LABELS: Record<string, string> = {
  MATCHED: "Evidence matched",
  VARIANCE: "Variance detected",
  MISSING_EVIDENCE: "Unavailable (missing evidence)",
  NOT_APPLICABLE: "Not applicable",
};

function formatCodeLabel(code: string): string {
  const cleaned = code.trim().replace(/_/g, " ").toLowerCase();
  if (!cleaned) {
    return code;
  }
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}

function readableCaseStatus(status: CaseStatus | string): string {
  return CASE_STATUS_LABELS[status as CaseStatus] ?? formatCodeLabel(status);
}

function readablePauseReason(reason: string): string {
  return PAUSE_REASON_LABELS[reason] ?? formatCodeLabel(reason);
}

function readableInjectionStatus(status: string): string {
  if (status === "CLEAN") return "Clean";
  if (status === "QUARANTINED") return "Quarantined";
  if (status === "SCAN_UNAVAILABLE") return "Scan unavailable";
  return formatCodeLabel(status);
}

function readableVarianceBasis(basis: string): string {
  return VARIANCE_BASIS_LABELS[basis] ?? formatCodeLabel(basis);
}

function readableVerdict(verdict: string): string {
  return VERDICT_LABELS[verdict] ?? formatCodeLabel(verdict);
}

function readableEvidenceStatus(status: string): string {
  return EVIDENCE_STATUS_LABELS[status] ?? formatCodeLabel(status);
}

type SignedTone = "positive" | "negative" | "zero" | "invalid";

type ErpPostingState =
  | { kind: "reference"; reference: string }
  | { kind: "unknown" }
  | { kind: "absent" };

function hasConfirmedUnknownErpOutcome(detail: CaseDetailResponse): boolean {
  const { pause_reason } = detail.case_summary;
  if (pause_reason === "UNKNOWN_OUTCOME" || pause_reason === "RECONCILE_UNKNOWN") {
    return true;
  }
  let latestUnknownSeq = -1;
  let latestReconciledSeq = -1;
  for (const event of detail.timeline_events) {
    const node = event.node_name.toLowerCase();
    if (
      node === "erp_unknown_outcome" ||
      node === "erp_receipt_payload_mismatch" ||
      event.verdict === "UNKNOWN_OUTCOME"
    ) {
      latestUnknownSeq = Math.max(latestUnknownSeq, event.cursor_seq);
    } else if (node === "erp_receipt_reconciled" || node === "erp_posted") {
      latestReconciledSeq = Math.max(latestReconciledSeq, event.cursor_seq);
    }
  }
  return latestUnknownSeq >= 0 && latestUnknownSeq > latestReconciledSeq;
}

function getErpPostingState(detail: CaseDetailResponse): ErpPostingState {
  const ref = detail.case_summary.erp_posting_id;
  if (typeof ref === "string" && ref.trim().length > 0) {
    return { kind: "reference", reference: ref };
  }
  if (hasConfirmedUnknownErpOutcome(detail)) {
    return { kind: "unknown" };
  }
  return { kind: "absent" };
}

function signedTone(value: string): SignedTone {
  if (!isValidDecimalString(value)) {
    return "invalid";
  }
  const cmp = compareDecimalStrings(value, "0");
  if (cmp > 0) {
    return "positive";
  }
  if (cmp < 0) {
    return "negative";
  }
  return "zero";
}

function unsignedMagnitude(value: string): string {
  return formatDecimalString(value).replace(/^[+-]/, "");
}

function unitWordForMagnitude(magnitude: string): string {
  if (isValidDecimalString(magnitude) && compareDecimalStrings(magnitude, "1") === 0) {
    return "unit";
  }
  return "units";
}

interface QtyShortfallSummary {
  lineId: string;
  magnitude: string;
  label: string;
}

function getLineQtyShortfall(line: LedgerLineResponse): QtyShortfallSummary | null {
  if (
    line.evidence_status === "MISSING_EVIDENCE" ||
    line.evidence_status === "NOT_APPLICABLE" ||
    line.receipt_qty === null ||
    line.received_qty_delta === null ||
    !isValidDecimalString(line.received_qty_delta)
  ) {
    return null;
  }
  if (compareDecimalStrings(line.received_qty_delta, "0") >= 0) {
    return null;
  }
  const magnitude = unsignedMagnitude(line.received_qty_delta);
  return {
    lineId: line.line_id,
    magnitude,
    label: `${magnitude} ${unitWordForMagnitude(magnitude)} missing`,
  };
}

function getLineQtyDeltaNote(line: LedgerLineResponse): { text: string; toneClass: string } | null {
  if (
    line.evidence_status === "MISSING_EVIDENCE" ||
    line.evidence_status === "NOT_APPLICABLE" ||
    line.receipt_qty === null ||
    line.received_qty_delta === null ||
    !isValidDecimalString(line.received_qty_delta)
  ) {
    return null;
  }
  const cmp = compareDecimalStrings(line.received_qty_delta, "0");
  if (cmp < 0) {
    const magnitude = unsignedMagnitude(line.received_qty_delta);
    return {
      text: `${magnitude} ${unitWordForMagnitude(magnitude)} missing`,
      toneClass: "ml-delta-shortfall",
    };
  }
  if (cmp > 0) {
    const magnitude = unsignedMagnitude(line.received_qty_delta);
    return {
      text: `${magnitude} ${unitWordForMagnitude(magnitude)} over`,
      toneClass: "ml-delta-positive",
    };
  }
  return null;
}

function UnavailableCell({
  label,
  detail,
  align = "right",
}: {
  label: string;
  detail?: string;
  align?: "left" | "right";
}) {
  return (
    <span className={`ml-unavailable${align === "left" ? " ml-unavailable-left" : ""}`}>
      <span className="ml-unavailable-label">{label}</span>
      {detail ? <span className="ml-unavailable-sub">{detail}</span> : null}
    </span>
  );
}

function renderMissingPo(line: LedgerLineResponse) {
  if (line.evidence_status === "NOT_APPLICABLE") {
    return <UnavailableCell label="Not applicable" />;
  }
  return <UnavailableCell label="Unavailable" detail="Missing evidence" />;
}

function renderMissingReceiptQty(line: LedgerLineResponse) {
  if (line.evidence_status === "NOT_APPLICABLE") {
    return <UnavailableCell label="Not applicable" />;
  }
  if (line.evidence_status === "MISSING_EVIDENCE") {
    return <UnavailableCell label="Unavailable" detail="No receipt" />;
  }
  return <UnavailableCell label="Unavailable" detail="Not supplied" />;
}

function renderMissingReceiptAmount(line: LedgerLineResponse) {
  if (line.receipt_qty === null && line.evidence_status === "MISSING_EVIDENCE") {
    return <UnavailableCell label="Unavailable" detail="No receipt" />;
  }
  return <UnavailableCell label="Not supplied" />;
}

function renderMissingDelta(line: LedgerLineResponse) {
  if (line.evidence_status === "MISSING_EVIDENCE") {
    return <UnavailableCell label="Unavailable" detail="Missing evidence" />;
  }
  return <UnavailableCell label="Not applicable" />;
}

function MoneyValue({ value, currency }: { value: string | null; currency?: string }) {
  if (value === null) {
    return <UnavailableCell label="Unavailable" detail="Missing evidence" />;
  }
  return (
    <span className="tabular">
      {formatDecimalString(value)}
      {currency ? ` ${currency}` : ""}
    </span>
  );
}

function SignedValue({
  value,
  suffix,
  kind = "money",
}: {
  value: string;
  suffix?: string;
  kind?: "money" | "qty";
}) {
  const tone = signedTone(value);
  let toneClass = "";
  if (tone === "positive") {
    toneClass = "ml-delta-positive";
  } else if (tone === "negative") {
    toneClass = kind === "qty" ? "ml-delta-shortfall" : "ml-delta-negative";
  } else if (tone === "zero") {
    toneClass = "ml-delta-zero";
  }
  return (
    <span className={`tabular${toneClass ? ` ${toneClass}` : ""}`}>
      {formatSignedDecimalString(value)}
      {suffix ? suffix : ""}
    </span>
  );
}

export function MatchLedger({
  detail,
  selectedLineId,
  onSelectLine,
  onOpenCitation,
}: MatchLedgerProps) {
  const idPrefix = useId();
  const detailsRef = useRef<HTMLDetailsElement | null>(null);
  const detailsSummaryRef = useRef<HTMLElement | null>(null);
  const grpLineId = `${idPrefix}-grp-line`;
  const grpInvoiceId = `${idPrefix}-grp-invoice`;
  const grpPoId = `${idPrefix}-grp-po`;
  const grpReceiptId = `${idPrefix}-grp-receipt`;
  const grpDeltaId = `${idPrefix}-grp-delta`;
  const colInvQtyId = `${idPrefix}-inv-qty`;
  const colInvPriceId = `${idPrefix}-inv-price`;
  const colInvAmtId = `${idPrefix}-inv-amt`;
  const colPoQtyId = `${idPrefix}-po-qty`;
  const colPoPriceId = `${idPrefix}-po-price`;
  const colPoAmtId = `${idPrefix}-po-amt`;
  const colRcptQtyId = `${idPrefix}-rcpt-qty`;
  const colRcptAmtId = `${idPrefix}-rcpt-amt`;
  const colDeltaPricePctId = `${idPrefix}-delta-price-pct`;
  const colDeltaAmtId = `${idPrefix}-delta-amt`;
  const colDeltaQtyId = `${idPrefix}-delta-qty`;
  const colDeltaVerdictId = `${idPrefix}-delta-verdict`;
  const tfootInvId = `${idPrefix}-tfoot-inv`;
  const tfootMatchedId = `${idPrefix}-tfoot-matched`;
  const tfootVarianceId = `${idPrefix}-tfoot-variance`;

  const summary = detail.case_summary;
  const currency = summary.currency;
  const providerLabel =
    summary.llm_provider === "mock"
      ? "Mock"
      : summary.llm_provider === "azure"
        ? "Azure"
        : summary.llm_provider;

  const varianceTone: SignedTone | "missing" =
    summary.variance_amount === null ? "missing" : signedTone(summary.variance_amount);

  const variancePanelClass =
    varianceTone === "missing"
      ? "ml-summary-panel ml-summary-panel-variance ml-summary-panel-variance-missing"
      : varianceTone === "negative"
        ? "ml-summary-panel ml-summary-panel-variance ml-summary-panel-variance-negative"
        : varianceTone === "zero"
          ? "ml-summary-panel ml-summary-panel-variance ml-summary-panel-variance-zero"
          : "ml-summary-panel ml-summary-panel-variance";

  const shortfalls = detail.ledger_lines
    .map(getLineQtyShortfall)
    .filter((item): item is QtyShortfallSummary => item !== null);
  const hasAbsentReceipt = detail.ledger_lines.some(
    (line) => line.receipt_qty === null && line.evidence_status === "MISSING_EVIDENCE",
  );
  const singleShortfall =
    detail.ledger_lines.length === 1 && shortfalls.length === 1 ? shortfalls[0] : null;
  const erpPosting = getErpPostingState(detail);

  const handleDetailsKeyDown = (event: ReactKeyboardEvent<HTMLDetailsElement>) => {
    if (event.key === "Escape" && detailsRef.current?.open) {
      event.preventDefault();
      event.stopPropagation();
      detailsRef.current.open = false;
      detailsSummaryRef.current?.focus();
    }
  };

  return (
    <section id="ledger-section" className="section-card ml-card" aria-labelledby="case-heading">
      <div className="ml-header">
        <div className="ml-title-row">
          <h1 id="case-heading" className="ml-title">
            Invoice <span className="ml-invoice-id">{summary.external_invoice_id}</span> ·{" "}
            <span className="ml-vendor-name">{summary.vendor_name}</span>
          </h1>
        </div>
        <div className="ml-meta-row">
          <span
            className={`badge badge-${caseStatusTone(summary.status)}`}
            data-status={summary.status}
            title={summary.status}
          >
            <CaseStatusIcon status={summary.status} />
            <span>{readableCaseStatus(summary.status)}</span>
          </span>
          {summary.injection_status !== "CLEAN" ? (
            <span
              className={`badge badge-${injectionStatusTone(summary.injection_status)}`}
              data-injection-status={summary.injection_status}
              title={summary.injection_status}
            >
              <ShieldExclamationPoint size={14} aria-hidden="true" />
              <span>{readableInjectionStatus(summary.injection_status)}</span>
            </span>
          ) : null}
          <span className="ml-meta-item">
            Tenant <span className="mono">{detail.tenant_short_code}</span>
          </span>
          {summary.po_number ? (
            <span className="ml-meta-item mono">PO {summary.po_number}</span>
          ) : (
            <span className="ml-meta-missing">PO unavailable</span>
          )}
        </div>
        {summary.pause_reason ? (
          <div className="banner banner-review ml-pause-reason" role="status">
            <Pause size={16} aria-hidden="true" />
            <div className="banner-body">
              <span>
                <strong>Needs review:</strong> {readablePauseReason(summary.pause_reason)}
              </span>
            </div>
          </div>
        ) : null}
      </div>

      <dl className="ml-summary-grid" aria-label="Document comparison summary">
        <div className={variancePanelClass}>
          <dt className="ml-summary-label">Variance requiring review</dt>
          <dd className="ml-summary-value-row">
            {summary.variance_amount === null ? (
              <UnavailableCell label="Unavailable" detail="Missing evidence" align="left" />
            ) : (
              <span className="ml-summary-value ml-summary-value-variance">
                {formatSignedDecimalString(summary.variance_amount)}{" "}
                <span className="ml-currency-code">{currency}</span>
              </span>
            )}
            {singleShortfall ? (
              <span className="ml-attention-chip">
                <TriangleExclamationPoint size={12} aria-hidden="true" />
                {singleShortfall.label}
              </span>
            ) : null}
            {!singleShortfall && hasAbsentReceipt ? (
              <span className="ml-attention-chip-muted">Receipt unavailable</span>
            ) : null}
          </dd>
          {!singleShortfall && shortfalls.length > 0 ? (
            <dd>
              <ul className="ml-shortfall-list" aria-label="Line quantity shortfalls">
                {shortfalls.map((item) => (
                  <li key={item.lineId} className="ml-attention-chip">
                    <TriangleExclamationPoint size={12} aria-hidden="true" />
                    <span className="mono">{item.lineId}</span>: {item.label}
                  </li>
                ))}
              </ul>
            </dd>
          ) : null}
          <dd className="ml-summary-sub">
            Variance %:{" "}
            {summary.variance_pct === null ? (
              <span>
                {summary.variance_amount === null ? "Unavailable" : "Not applicable"}
              </span>
            ) : (
              <span className="amount tabular">
                {formatSignedDecimalString(summary.variance_pct)}%
              </span>
            )}
            {varianceTone === "negative" ? " · Under billed vs supported" : null}
          </dd>
        </div>

        <div className="ml-summary-panel ml-summary-panel-supported">
          <dt className="ml-summary-label">Matched payable (supported)</dt>
          <dd className="ml-summary-value-row">
            {summary.matched_payable_total === null ? (
              <UnavailableCell label="Unavailable" detail="Missing evidence" align="left" />
            ) : (
              <span className="ml-summary-value">
                {formatDecimalString(summary.matched_payable_total)}{" "}
                <span className="ml-currency-code">{currency}</span>
              </span>
            )}
          </dd>
          <dd
            className={`ml-posting-state${
              erpPosting.kind === "reference"
                ? " ml-posting-state-posted"
                : erpPosting.kind === "unknown"
                  ? " ml-delta-shortfall"
                  : ""
            }`}
          >
            {erpPosting.kind === "reference" ? (
              <>
                <Check size={12} aria-hidden="true" />
                <span>
                  ERP posting ref:{" "}
                  <span className="mono">{erpPosting.reference}</span>
                </span>
              </>
            ) : erpPosting.kind === "unknown" ? (
              <>
                <TriangleExclamationPoint size={12} aria-hidden="true" />
                <span>ERP outcome unknown — reconciliation required</span>
              </>
            ) : (
              <>
                <Info size={12} aria-hidden="true" />
                <span>No ERP posting reference</span>
              </>
            )}
          </dd>
        </div>

        <div className="ml-summary-panel ml-summary-panel-invoiced">
          <dt className="ml-summary-label">Invoice total (supplier billed)</dt>
          <dd className="ml-summary-value-row">
            <span className="ml-summary-value">
              {formatDecimalString(summary.invoice_total)}{" "}
              <span className="ml-currency-code">{currency}</span>
            </span>
          </dd>
          <dd className="ml-summary-sub">
            {detail.ledger_lines.length === 1
              ? "1 line item"
              : `${detail.ledger_lines.length} line items`}{" "}
            · Currency <span className="mono">{currency}</span>
          </dd>
        </div>
      </dl>

      {summary.evaluated_policy_version !== summary.policy_version ? (
        <p className="ml-policy-drift" role="status">
          <Info size={14} aria-hidden="true" />
          <span>
            Evaluated under policy v{summary.evaluated_policy_version}; live policy version is v
            {summary.policy_version}. Paused cases are re-evaluated on resume only.
          </span>
        </p>
      ) : null}

      <details
        ref={detailsRef}
        className="ml-details"
        onKeyDown={handleDetailsKeyDown}
      >
        <summary ref={detailsSummaryRef} className="ml-details-summary">
          Case details &amp; technical metadata
        </summary>
        <div className="ml-details-body">
          <dl className="ml-tech-grid" aria-label="Technical case metadata">
            <div className="ml-context-item">
              <dt>Case ID</dt>
              <dd>{summary.id}</dd>
            </div>
            <div className="ml-context-item">
              <dt>Tenant ID</dt>
              <dd>
                {detail.tenant_short_code} · {detail.tenant_id}
              </dd>
            </div>
            <div className="ml-context-item">
              <dt>Workflow status</dt>
              <dd>{summary.status}</dd>
            </div>
            {summary.pause_reason ? (
              <div className="ml-context-item">
                <dt>Pause reason code</dt>
                <dd>{summary.pause_reason}</dd>
              </div>
            ) : null}
            <div className="ml-context-item">
              <dt>Injection scan</dt>
              <dd>{summary.injection_status}</dd>
            </div>
            <div className="ml-context-item">
              <dt>Variance basis</dt>
              <dd>
                {readableVarianceBasis(summary.variance_basis)} ({summary.variance_basis})
              </dd>
            </div>
            <div className="ml-context-item">
              <dt>Provider</dt>
              <dd>
                {providerLabel} ({summary.llm_provider})
              </dd>
            </div>
            <div className="ml-context-item">
              <dt>Data source</dt>
              <dd>{summary.synthetic_demo_data ? "Synthetic demo data" : "Tenant data"}</dd>
            </div>
            <div className="ml-context-item">
              <dt>Policy version</dt>
              <dd>v{summary.policy_version}</dd>
            </div>
            <div className="ml-context-item">
              <dt>Evaluated policy</dt>
              <dd>v{summary.evaluated_policy_version}</dd>
            </div>
            <div className="ml-context-item">
              <dt>Checkpoint version</dt>
              <dd>v{summary.checkpoint_version}</dd>
            </div>
            <div className="ml-context-item">
              <dt>ERP posting</dt>
              <dd>
                {erpPosting.kind === "reference"
                  ? erpPosting.reference
                  : erpPosting.kind === "unknown"
                    ? "Outcome unknown — reconciliation required"
                    : "No ERP posting reference"}
              </dd>
            </div>
          </dl>
          <p className="ml-tech-notes">
            Exact server decimal strings are shown without client-side recalculation. Unavailable
            or missing evidence is never treated as zero or matched; matched payable is separate
            from ERP posting. Receipt amount appears only when supplied by the backend (otherwise
            Not supplied, or Unavailable when no receipt exists). Subtotal, taxes and fees are
            shown only when supplied by server evidence. Unit-price percentage, amount delta and
            received-quantity delta are separate measures; zero baselines are marked Not
            applicable.
          </p>
        </div>
      </details>

      <div className="ml-table-header">
        <h2 id="ledger-heading" tabIndex={-1} className="ml-section-heading">
          Three-way match ledger
        </h2>
        <span className="small muted">
          Select a line to link Invoice, Legacy ERP PO, Goods Receipt and contract clause evidence.
        </span>
      </div>

      <p className="ml-scroll-hint">
        Scroll this table horizontally to compare Invoice, PO, Goods Receipt and deltas.
      </p>

      <div
        className="ml-table-scroll"
        role="region"
        aria-label="Three-way match ledger table, scrolls horizontally"
        tabIndex={0}
      >
        <table className="ml-table" role="table">
          <caption>
            Three-way match ledger for invoice {summary.external_invoice_id} ({currency}).
          </caption>
          <thead role="rowgroup">
            <tr className="ml-group-row" role="row">
              <th
                id={grpLineId}
                rowSpan={2}
                scope="col"
                role="columnheader"
                className="ml-left"
              >
                Line / item / unit
              </th>
              <th
                id={grpInvoiceId}
                colSpan={3}
                scope="colgroup"
                role="columnheader"
                className="ml-group-start ml-group-invoice"
              >
                Invoice (billed)
              </th>
              <th
                id={grpPoId}
                colSpan={3}
                scope="colgroup"
                role="columnheader"
                className="ml-group-start ml-group-po"
              >
                Legacy ERP PO (ordered)
              </th>
              <th
                id={grpReceiptId}
                colSpan={2}
                scope="colgroup"
                role="columnheader"
                className="ml-group-start ml-group-receipt"
              >
                Goods Receipt (arrived)
              </th>
              <th
                id={grpDeltaId}
                colSpan={4}
                scope="colgroup"
                role="columnheader"
                className="ml-group-start ml-group-delta"
              >
                Deltas &amp; Verdict
              </th>
            </tr>
            <tr role="row">
              <th id={colInvQtyId} scope="col" role="columnheader" className="ml-group-start">
                Qty
              </th>
              <th id={colInvPriceId} scope="col" role="columnheader">
                Unit price
              </th>
              <th id={colInvAmtId} scope="col" role="columnheader">
                Amount
              </th>
              <th id={colPoQtyId} scope="col" role="columnheader" className="ml-group-start">
                Qty
              </th>
              <th id={colPoPriceId} scope="col" role="columnheader">
                Unit price
              </th>
              <th id={colPoAmtId} scope="col" role="columnheader">
                Amount
              </th>
              <th id={colRcptQtyId} scope="col" role="columnheader" className="ml-group-start">
                Qty
              </th>
              <th id={colRcptAmtId} scope="col" role="columnheader">
                Amount
              </th>
              <th id={colDeltaPricePctId} scope="col" role="columnheader" className="ml-group-start">
                Unit price %
              </th>
              <th id={colDeltaAmtId} scope="col" role="columnheader">
                Amount delta
              </th>
              <th id={colDeltaQtyId} scope="col" role="columnheader">
                Received qty delta
              </th>
              <th id={colDeltaVerdictId} scope="col" role="columnheader" className="ml-left">
                Verdict &amp; clause
              </th>
            </tr>
          </thead>
          <tbody role="rowgroup">
            {detail.ledger_lines.length === 0 ? (
              <tr role="row" className="ml-row-empty">
                <td colSpan={13} role="cell" className="ml-left ml-cell-empty">
                  <div className="empty-state">
                    <h3>Ledger evidence unavailable</h3>
                    <p className="small muted">
                      No ledger lines were returned for this case. Missing evidence gates financial
                      actions and is never substituted with zero or matched values.
                    </p>
                  </div>
                </td>
              </tr>
            ) : (
              detail.ledger_lines.map((line, lineIndex) => {
                const selected = selectedLineId === line.line_id;
                const linkedCell = selected ? " ml-cell-linked" : "";
                const deltaCell = selected ? " ml-cell-delta" : "";
                const rowClass = selected ? "ml-row-selected" : undefined;
                const qtyNote = getLineQtyDeltaNote(line);
                const rowHeaderId = `${idPrefix}-row-${lineIndex}`;

                return (
                  <tr
                    key={line.line_id}
                    role="row"
                    className={rowClass}
                    data-selected={selected ? "true" : undefined}
                  >
                    <th
                      id={rowHeaderId}
                      scope="row"
                      role="rowheader"
                      headers={grpLineId}
                      className="ml-left"
                    >
                      <div className="ml-line-meta">
                        <div className="ml-line-id-row">
                          <span className="ml-line-id">{line.line_id}</span>
                          {selected ? (
                            <span className="ml-selected-marker">
                              <Check size={12} aria-hidden="true" />
                              Selected
                            </span>
                          ) : null}
                        </div>
                        <span className="ml-line-sku">{line.sku}</span>
                        {line.description ? (
                          <span className="ml-line-desc">{line.description}</span>
                        ) : null}
                        <span className="ml-line-unit">
                          Unit: {line.unit ?? "Not supplied"}
                        </span>
                        <div className="ml-row-actions">
                          <button
                            type="button"
                            id={`line-inspect-${line.line_id}`}
                            data-line-id={line.line_id}
                            className="btn btn-quiet btn-small ml-inspect-btn"
                            aria-pressed={selected}
                            aria-label={`Inspect variance ${line.line_id}`}
                            onClick={() => onSelectLine(line.line_id)}
                          >
                            {selected ? "Inspecting" : "Inspect variance"} {line.line_id}
                          </button>
                        </div>
                      </div>
                    </th>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpInvoiceId} ${colInvQtyId}`}
                      className={`ml-num ml-group-start ml-group-invoice${deltaCell}`}
                    >
                      <span className="ml-mobile-group-label" aria-hidden="true">
                        Invoice (billed)
                      </span>
                      <span className="ml-cell-label" aria-hidden="true">
                        Qty
                      </span>
                      <span className="ml-cell-value">{formatDecimalString(line.invoice_qty)}</span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpInvoiceId} ${colInvPriceId}`}
                      className={`ml-num${deltaCell}`}
                    >
                      <span className="ml-cell-label" aria-hidden="true">
                        Unit price
                      </span>
                      <span className="ml-cell-value">
                        {formatDecimalString(line.invoice_unit_price)}
                      </span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpInvoiceId} ${colInvAmtId}`}
                      className={`ml-num${linkedCell}`}
                    >
                      <span className="ml-cell-label" aria-hidden="true">
                        Amount
                      </span>
                      <span className="ml-cell-value">
                        {formatDecimalString(line.invoice_amount)}
                      </span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpPoId} ${colPoQtyId}`}
                      className={`ml-num ml-group-start ml-group-po${deltaCell}`}
                    >
                      <span className="ml-mobile-group-label" aria-hidden="true">
                        Legacy ERP PO (ordered)
                      </span>
                      <span className="ml-cell-label" aria-hidden="true">
                        Qty
                      </span>
                      <span className="ml-cell-value">
                        {line.po_qty === null ? renderMissingPo(line) : formatDecimalString(line.po_qty)}
                      </span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpPoId} ${colPoPriceId}`}
                      className={`ml-num${deltaCell}`}
                    >
                      <span className="ml-cell-label" aria-hidden="true">
                        Unit price
                      </span>
                      <span className="ml-cell-value">
                        {line.po_unit_price === null
                          ? renderMissingPo(line)
                          : formatDecimalString(line.po_unit_price)}
                      </span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpPoId} ${colPoAmtId}`}
                      className={`ml-num${linkedCell}`}
                    >
                      <span className="ml-cell-label" aria-hidden="true">
                        Amount
                      </span>
                      <span className="ml-cell-value">
                        {line.po_amount === null
                          ? renderMissingPo(line)
                          : formatDecimalString(line.po_amount)}
                      </span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpReceiptId} ${colRcptQtyId}`}
                      className={`ml-num ml-group-start ml-group-receipt${linkedCell}`}
                    >
                      <span className="ml-mobile-group-label" aria-hidden="true">
                        Goods Receipt (arrived)
                      </span>
                      <span className="ml-cell-label" aria-hidden="true">
                        Qty
                      </span>
                      <span className="ml-cell-value">
                        {line.receipt_qty === null
                          ? renderMissingReceiptQty(line)
                          : formatDecimalString(line.receipt_qty)}
                      </span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpReceiptId} ${colRcptAmtId}`}
                      className={`ml-num${deltaCell}`}
                    >
                      <span className="ml-cell-label" aria-hidden="true">
                        Amount
                      </span>
                      <span className="ml-cell-value">
                        {line.receipt_amount === null
                          ? renderMissingReceiptAmount(line)
                          : formatDecimalString(line.receipt_amount)}
                      </span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpDeltaId} ${colDeltaPricePctId}`}
                      className={`ml-num ml-group-start ml-group-delta${deltaCell}`}
                    >
                      <span className="ml-mobile-group-label" aria-hidden="true">
                        Deltas &amp; Verdict
                      </span>
                      <span className="ml-cell-label" aria-hidden="true">
                        Unit price %
                      </span>
                      <span className="ml-cell-value">
                        {line.unit_price_pct_delta === null ? (
                          renderMissingDelta(line)
                        ) : (
                          <SignedValue value={line.unit_price_pct_delta} suffix="%" />
                        )}
                      </span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpDeltaId} ${colDeltaAmtId}`}
                      className={`ml-num${deltaCell}`}
                    >
                      <span className="ml-cell-label" aria-hidden="true">
                        Amount delta
                      </span>
                      <span className="ml-cell-value">
                        {line.amount_delta === null ? (
                          renderMissingDelta(line)
                        ) : (
                          <SignedValue value={line.amount_delta} suffix={` ${currency}`} />
                        )}
                      </span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpDeltaId} ${colDeltaQtyId}`}
                      className={`ml-num${deltaCell}`}
                    >
                      <span className="ml-cell-label" aria-hidden="true">
                        Received qty delta
                      </span>
                      <span className="ml-cell-value">
                        {line.received_qty_delta === null ? (
                          renderMissingDelta(line)
                        ) : (
                          <span className="ml-delta-stack">
                            <SignedValue value={line.received_qty_delta} kind="qty" />
                            {qtyNote ? (
                              <span className={`ml-delta-note ${qtyNote.toneClass}`}>
                                {qtyNote.text}
                              </span>
                            ) : null}
                          </span>
                        )}
                      </span>
                    </td>
                    <td
                      role="cell"
                      headers={`${rowHeaderId} ${grpDeltaId} ${colDeltaVerdictId}`}
                      className={`ml-left ml-cell-verdict${deltaCell}`}
                    >
                      <span className="ml-cell-label" aria-hidden="true">
                        Verdict &amp; clause
                      </span>
                      <span className="ml-cell-value">
                        <div className="ml-verdict">
                          <span
                            className="badge badge-muted"
                            data-verdict={line.verdict}
                            title={line.verdict}
                          >
                            {readableVerdict(line.verdict)}
                          </span>
                          <span
                            className="small muted"
                            data-evidence-status={line.evidence_status}
                            title={line.evidence_status}
                          >
                            {readableEvidenceStatus(line.evidence_status)}
                          </span>
                          {line.linked_clause_id ? (
                            <>
                              <span className="ml-clause-ref">
                                <FileText size={12} aria-hidden="true" />
                                <span>
                                  Clause <span className="mono">{line.linked_clause_id}</span>
                                </span>
                              </span>
                              <button
                                type="button"
                                id={`line-citation-${line.line_id}`}
                                data-line-id={line.line_id}
                                className="link-button ml-citation-btn"
                                aria-label={`Open source citation for ${line.line_id}`}
                                onClick={(event) => onOpenCitation(line, event.currentTarget)}
                              >
                                Open source citation
                              </button>
                            </>
                          ) : (
                            <span className="small muted">No linked clause supplied</span>
                          )}
                        </div>
                      </span>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
          <tfoot role="rowgroup">
            <tr role="row">
              <th id={tfootInvId} scope="row" role="rowheader" colSpan={9}>
                Invoice total ({currency})
              </th>
              <td role="cell" headers={tfootInvId} colSpan={4} className="ml-num">
                <MoneyValue value={summary.invoice_total} currency={currency} />
              </td>
            </tr>
            <tr role="row">
              <th id={tfootMatchedId} scope="row" role="rowheader" colSpan={9}>
                Matched payable total ({currency})
                <span className="ml-tfoot-note">
                  {erpPosting.kind === "reference"
                    ? `Server-supported payable · ERP posting ref: ${erpPosting.reference}`
                    : erpPosting.kind === "unknown"
                      ? "Server-supported payable · ERP outcome unknown — reconciliation required"
                      : "Server-supported payable · No ERP posting reference"}
                </span>
              </th>
              <td role="cell" headers={tfootMatchedId} colSpan={4} className="ml-num">
                <MoneyValue value={summary.matched_payable_total} currency={currency} />
              </td>
            </tr>
            <tr role="row" className="ml-tfoot-variance">
              <th id={tfootVarianceId} scope="row" role="rowheader" colSpan={9}>
                Variance amount ({currency}, signed)
              </th>
              <td role="cell" headers={tfootVarianceId} colSpan={4} className="ml-num">
                {summary.variance_amount === null ? (
                  <UnavailableCell label="Unavailable" detail="Missing evidence" />
                ) : (
                  <SignedValue value={summary.variance_amount} suffix={` ${currency}`} />
                )}
              </td>
            </tr>
          </tfoot>
        </table>
      </div>
    </section>
  );
}
