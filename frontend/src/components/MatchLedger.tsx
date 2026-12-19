import {
  Check,
  FileText,
  Info,
  Pause,
  TriangleExclamationPoint,
} from "lucide-react";
import type { CaseDetailResponse, LedgerLineResponse } from "../api/types";
import {
  compareDecimalStrings,
  formatDecimalString,
  formatSignedDecimalString,
  isValidDecimalString,
} from "../lib/decimal";
import { CaseStatusBadge, InjectionStatusBadge } from "./StatusBadge";
import "./MatchLedger.css";

interface MatchLedgerProps {
  detail: CaseDetailResponse;
  selectedLineId: string | null;
  onSelectLine: (lineId: string) => void;
  onOpenCitation: (line: LedgerLineResponse) => void;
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

  return (
    <section className="section-card ml-card" aria-labelledby="case-heading">
      <div className="ml-header">
        <div className="ml-title-row">
          <h1 id="case-heading" className="ml-title">
            Invoice <span className="ml-invoice-id">{summary.external_invoice_id}</span> ·{" "}
            <span className="ml-vendor-name">{summary.vendor_name}</span>
          </h1>
        </div>
        <div className="ml-meta-row">
          <CaseStatusBadge status={summary.status} />
          <InjectionStatusBadge status={summary.injection_status} />
          {summary.synthetic_demo_data ? (
            <span className="badge badge-muted">
              <Info size={14} aria-hidden="true" />
              Synthetic demo data
            </span>
          ) : null}
          <span className="badge badge-muted">Provider: {providerLabel}</span>
          <span className="ml-meta-item">
            Tenant: <span className="mono">{detail.tenant_short_code}</span> ·{" "}
            <span className="mono">{detail.tenant_id}</span>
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
                <strong>Pause reason:</strong>{" "}
                <span className="mono">{summary.pause_reason}</span>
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
              <span className="mono tabular">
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

      <dl className="ml-context-bar" aria-label="Evaluation metadata">
        <div className="ml-context-item">
          <dt>Variance basis</dt>
          <dd>{summary.variance_basis}</dd>
        </div>
        <div className="ml-context-item">
          <dt>Policy version</dt>
          <dd>v{summary.policy_version}</dd>
        </div>
        <div className="ml-context-item">
          <dt>Checkpoint version</dt>
          <dd>v{summary.checkpoint_version}</dd>
        </div>
        <div className="ml-context-item">
          <dt>Evaluated policy</dt>
          <dd>v{summary.evaluated_policy_version}</dd>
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

      <div className="ml-table-header">
        <h2 className="ml-section-heading">Three-way match ledger</h2>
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
        <table className="ml-table">
          <caption>
            Three-way match ledger for invoice {summary.external_invoice_id} ({currency}). Exact
            server decimal strings are shown without client-side recalculation. Unavailable or
            missing evidence is never treated as zero or matched; matched payable is separate from
            ERP posting.
          </caption>
          <thead>
            <tr className="ml-group-row">
              <th rowSpan={2} scope="col" className="ml-left">
                Line / item / unit
              </th>
              <th colSpan={3} scope="colgroup" className="ml-group-start ml-group-invoice">
                Invoice (billed)
              </th>
              <th colSpan={3} scope="colgroup" className="ml-group-start ml-group-po">
                Legacy ERP PO (ordered)
              </th>
              <th colSpan={2} scope="colgroup" className="ml-group-start ml-group-receipt">
                Goods Receipt (arrived)
              </th>
              <th colSpan={4} scope="colgroup" className="ml-group-start ml-group-delta">
                Deltas &amp; Verdict
              </th>
            </tr>
            <tr>
              <th scope="col" className="ml-group-start">Qty</th>
              <th scope="col">Unit price</th>
              <th scope="col">Amount</th>
              <th scope="col" className="ml-group-start">Qty</th>
              <th scope="col">Unit price</th>
              <th scope="col">Amount</th>
              <th scope="col" className="ml-group-start">Qty</th>
              <th scope="col">Amount</th>
              <th scope="col" className="ml-group-start">Unit price %</th>
              <th scope="col">Amount delta</th>
              <th scope="col">Received qty delta</th>
              <th scope="col" className="ml-left">
                Verdict &amp; clause
              </th>
            </tr>
          </thead>
          <tbody>
            {detail.ledger_lines.length === 0 ? (
              <tr>
                <td colSpan={13} className="ml-left">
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
              detail.ledger_lines.map((line) => {
                const selected = selectedLineId === line.line_id;
                const linkedCell = selected ? " ml-cell-linked" : "";
                const deltaCell = selected ? " ml-cell-delta" : "";
                const rowClass = selected ? "ml-row-selected" : undefined;
                const qtyNote = getLineQtyDeltaNote(line);

                return (
                  <tr
                    key={line.line_id}
                    className={rowClass}
                    data-selected={selected ? "true" : undefined}
                  >
                    <th scope="row" className="ml-left">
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
                    <td className={`ml-num ml-group-start${deltaCell}`}>
                      {formatDecimalString(line.invoice_qty)}
                    </td>
                    <td className={`ml-num${deltaCell}`}>
                      {formatDecimalString(line.invoice_unit_price)}
                    </td>
                    <td className={`ml-num${linkedCell}`}>
                      {formatDecimalString(line.invoice_amount)}
                    </td>
                    <td className={`ml-num ml-group-start${deltaCell}`}>
                      {line.po_qty === null ? renderMissingPo(line) : formatDecimalString(line.po_qty)}
                    </td>
                    <td className={`ml-num${deltaCell}`}>
                      {line.po_unit_price === null
                        ? renderMissingPo(line)
                        : formatDecimalString(line.po_unit_price)}
                    </td>
                    <td className={`ml-num${linkedCell}`}>
                      {line.po_amount === null
                        ? renderMissingPo(line)
                        : formatDecimalString(line.po_amount)}
                    </td>
                    <td className={`ml-num ml-group-start${linkedCell}`}>
                      {line.receipt_qty === null
                        ? renderMissingReceiptQty(line)
                        : formatDecimalString(line.receipt_qty)}
                    </td>
                    <td className={`ml-num${deltaCell}`}>
                      {line.receipt_amount === null
                        ? renderMissingReceiptAmount(line)
                        : formatDecimalString(line.receipt_amount)}
                    </td>
                    <td className={`ml-num ml-group-start${deltaCell}`}>
                      {line.unit_price_pct_delta === null ? (
                        renderMissingDelta(line)
                      ) : (
                        <SignedValue value={line.unit_price_pct_delta} suffix="%" />
                      )}
                    </td>
                    <td className={`ml-num${deltaCell}`}>
                      {line.amount_delta === null ? (
                        renderMissingDelta(line)
                      ) : (
                        <SignedValue value={line.amount_delta} suffix={` ${currency}`} />
                      )}
                    </td>
                    <td className={`ml-num${deltaCell}`}>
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
                    </td>
                    <td className={`ml-left${deltaCell}`}>
                      <div className="ml-verdict">
                        <span className="badge badge-muted mono">{line.verdict}</span>
                        <span className="small muted mono">{line.evidence_status}</span>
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
                              className="link-button ml-citation-btn"
                              aria-label={`Open source citation for ${line.line_id}`}
                              onClick={() => onOpenCitation(line)}
                            >
                              Open source citation
                            </button>
                          </>
                        ) : (
                          <span className="small muted">No linked clause supplied</span>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
          <tfoot>
            <tr>
              <th scope="row" colSpan={9}>
                Invoice total ({currency})
              </th>
              <td colSpan={4} className="ml-num">
                <MoneyValue value={summary.invoice_total} currency={currency} />
              </td>
            </tr>
            <tr>
              <th scope="row" colSpan={9}>
                Matched payable total ({currency})
                <span className="ml-tfoot-note">
                  {erpPosting.kind === "reference"
                    ? `Server-supported payable · ERP posting ref: ${erpPosting.reference}`
                    : erpPosting.kind === "unknown"
                      ? "Server-supported payable · ERP outcome unknown — reconciliation required"
                      : "Server-supported payable · No ERP posting reference"}
                </span>
              </th>
              <td colSpan={4} className="ml-num">
                <MoneyValue value={summary.matched_payable_total} currency={currency} />
              </td>
            </tr>
            <tr className="ml-tfoot-variance">
              <th scope="row" colSpan={9}>
                Variance amount ({currency}, signed)
              </th>
              <td colSpan={4} className="ml-num">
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
      <p className="ml-footnote">
        Receipt amount appears only when supplied by the backend (otherwise Not supplied, or
        Unavailable when no receipt exists). Subtotal, taxes and fees are shown only when supplied
        by server evidence. Unit-price percentage, amount delta and received-quantity delta are
        separate measures; zero baselines are marked Not applicable.
      </p>
    </section>
  );
}
