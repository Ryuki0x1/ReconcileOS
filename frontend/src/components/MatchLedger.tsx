import { FileText, Info, Pause } from "lucide-react";
import type { CaseDetailResponse, LedgerLineResponse } from "../api/types";
import { formatDecimalString, formatSignedDecimalString } from "../lib/decimal";
import { CaseStatusBadge, InjectionStatusBadge } from "./StatusBadge";

interface MatchLedgerProps {
  detail: CaseDetailResponse;
  selectedLineId: string | null;
  onSelectLine: (lineId: string) => void;
  onOpenCitation: (line: LedgerLineResponse) => void;
}

function missingLabel(line: LedgerLineResponse, field: "po" | "receiptQty"): string {
  if (line.evidence_status === "NOT_APPLICABLE") {
    return "NOT_APPLICABLE";
  }
  if (line.evidence_status === "MISSING_EVIDENCE") {
    return "MISSING_EVIDENCE";
  }
  return field === "receiptQty" ? "Not supplied" : "MISSING_EVIDENCE";
}

function deltaMissingLabel(line: LedgerLineResponse): string {
  if (line.evidence_status === "NOT_APPLICABLE") {
    return "NOT_APPLICABLE";
  }
  if (line.evidence_status === "MISSING_EVIDENCE") {
    return "MISSING_EVIDENCE";
  }
  return "NOT_APPLICABLE";
}

function MoneyValue({ value, currency }: { value: string | null; currency?: string }) {
  if (value === null) {
    return <span className="ledger-missing">MISSING_EVIDENCE</span>;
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
}: {
  value: string | null;
  suffix?: string;
}) {
  if (value === null) {
    return <span className="ledger-missing">NOT_APPLICABLE</span>;
  }
  return (
    <span className="tabular">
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

  return (
    <section className="section-card" aria-labelledby="case-heading">
      <div className="case-header">
        <div className="case-title-row">
          <h1 id="case-heading">
            Invoice <span className="case-invoice-id">{summary.external_invoice_id}</span> ·{" "}
            <span>{summary.vendor_name}</span>
          </h1>
        </div>
        <div className="case-meta-row">
          <CaseStatusBadge status={summary.status} />
          <InjectionStatusBadge status={summary.injection_status} />
          {summary.synthetic_demo_data ? (
            <span className="badge badge-muted">
              <Info size={14} aria-hidden="true" />
              Synthetic demo data
            </span>
          ) : null}
          <span className="badge badge-muted">Provider: {providerLabel}</span>
          <span className="small muted">
            Tenant: {detail.tenant_short_code} · {detail.tenant_id}
          </span>
          {summary.po_number ? (
            <span className="small muted mono">PO {summary.po_number}</span>
          ) : (
            <span className="small muted mono">PO MISSING_EVIDENCE</span>
          )}
        </div>
        {summary.pause_reason ? (
          <div className="banner banner-review pause-reason" role="status">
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

      <dl className="metric-grid">
        <div className="metric">
          <dt>Currency</dt>
          <dd className="mono">{currency}</dd>
        </div>
        <div className="metric">
          <dt>Invoice total</dt>
          <dd className="mono tabular">{formatDecimalString(summary.invoice_total)} {currency}</dd>
        </div>
        <div className="metric">
          <dt>Matched payable total</dt>
          <dd className="mono tabular">
            {summary.matched_payable_total === null ? (
              <span className="ledger-missing">MISSING_EVIDENCE</span>
            ) : (
              `${formatDecimalString(summary.matched_payable_total)} ${currency}`
            )}
          </dd>
        </div>
        <div className="metric metric-emphasis">
          <dt>Variance amount</dt>
          <dd className="mono tabular">
            {summary.variance_amount === null ? (
              <span className="ledger-missing">MISSING_EVIDENCE</span>
            ) : (
              `${formatSignedDecimalString(summary.variance_amount)} ${currency}`
            )}
          </dd>
        </div>
        <div className="metric">
          <dt>Variance %</dt>
          <dd className="mono tabular">
            {summary.variance_pct === null ? (
              <span className="ledger-missing">
                {summary.variance_amount === null ? "MISSING_EVIDENCE" : "NOT_APPLICABLE"}
              </span>
            ) : (
              `${formatSignedDecimalString(summary.variance_pct)}%`
            )}
          </dd>
        </div>
        <div className="metric">
          <dt>Policy version</dt>
          <dd className="mono">v{summary.policy_version}</dd>
        </div>
        <div className="metric">
          <dt>Checkpoint version</dt>
          <dd className="mono">v{summary.checkpoint_version}</dd>
        </div>
        <div className="metric">
          <dt>Variance basis</dt>
          <dd className="mono small">{summary.variance_basis}</dd>
        </div>
      </dl>

      {summary.evaluated_policy_version !== summary.policy_version ? (
        <p className="small muted">
          Evaluated under policy v{summary.evaluated_policy_version}; live policy version is v
          {summary.policy_version}. Paused cases are re-evaluated on resume only.
        </p>
      ) : null}

      <div className="section-heading-row">
        <h2>Three-way match ledger</h2>
        <span className="small muted">
          Select a line to link Invoice, Legacy ERP PO, Goods Receipt and contract clause evidence.
        </span>
      </div>

      <div
        className="table-scroll"
        role="region"
        aria-label="Three-way match ledger table, scrolls horizontally"
        tabIndex={0}
      >
        <table className="ledger-table">
          <caption>
            Three-way match ledger for invoice {summary.external_invoice_id} ({currency}). Exact
            server decimal strings are shown without client-side recalculation; missing evidence is
            never treated as zero or matched.
          </caption>
          <thead>
            <tr>
              <th rowSpan={2} scope="col" className="ledger-left">
                Line / item / unit
              </th>
              <th colSpan={3} scope="colgroup">
                Invoice
              </th>
              <th colSpan={3} scope="colgroup">
                Legacy ERP PO
              </th>
              <th colSpan={2} scope="colgroup">
                Goods Receipt
              </th>
              <th colSpan={4} scope="colgroup">
                Deltas &amp; Verdict
              </th>
            </tr>
            <tr>
              <th scope="col">Qty</th>
              <th scope="col">Unit price</th>
              <th scope="col">Amount</th>
              <th scope="col">Qty</th>
              <th scope="col">Unit price</th>
              <th scope="col">Amount</th>
              <th scope="col">Qty</th>
              <th scope="col">Amount</th>
              <th scope="col">Unit price %</th>
              <th scope="col">Amount delta</th>
              <th scope="col">Received qty delta</th>
              <th scope="col" className="ledger-left">
                Verdict &amp; clause
              </th>
            </tr>
          </thead>
          <tbody>
            {detail.ledger_lines.length === 0 ? (
              <tr>
                <td colSpan={13} className="ledger-left">
                  <div className="empty-state">
                    <h3>Ledger evidence missing</h3>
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
                const highlight = selected ? " ledger-cell-highlight" : "";
                const deltaBg = selected ? " ledger-cell-delta" : "";
                const rowClass = selected ? "ledger-row-selected" : undefined;
                return (
                  <tr key={line.line_id} className={rowClass} data-selected={selected ? "true" : undefined}>
                    <th scope="row" className="ledger-left">
                      <div className="ledger-line-meta">
                        <span className="ledger-line-id">{line.line_id}</span>
                        <span className="mono">{line.sku}</span>
                        {line.description ? (
                          <span className="ledger-line-desc">{line.description}</span>
                        ) : null}
                        <span className="small muted">
                          Unit: {line.unit ?? "Not supplied"}
                        </span>
                        <div className="ledger-row-actions">
                          <button
                            type="button"
                            id={`line-inspect-${line.line_id}`}
                            className="btn btn-quiet btn-small"
                            aria-pressed={selected}
                            aria-label={`Inspect variance ${line.line_id}`}
                            onClick={() => onSelectLine(line.line_id)}
                          >
                            {selected ? "Inspecting" : "Inspect variance"} {line.line_id}
                          </button>
                          {selected ? (
                            <span className="queue-selected-label">Selected</span>
                          ) : null}
                        </div>
                      </div>
                    </th>
                    <td className={`ledger-num${highlight}`}>
                      {formatDecimalString(line.invoice_qty)}
                    </td>
                    <td className={`ledger-num${highlight}`}>
                      {formatDecimalString(line.invoice_unit_price)}
                    </td>
                    <td className={`ledger-num${highlight}`}>
                      {formatDecimalString(line.invoice_amount)}
                    </td>
                    <td className={`ledger-num${highlight}`}>
                      {line.po_qty === null ? (
                        <span className="ledger-missing">{missingLabel(line, "po")}</span>
                      ) : (
                        formatDecimalString(line.po_qty)
                      )}
                    </td>
                    <td className={`ledger-num${highlight}`}>
                      {line.po_unit_price === null ? (
                        <span className="ledger-missing">{missingLabel(line, "po")}</span>
                      ) : (
                        formatDecimalString(line.po_unit_price)
                      )}
                    </td>
                    <td className={`ledger-num${highlight}`}>
                      {line.po_amount === null ? (
                        <span className="ledger-missing">{missingLabel(line, "po")}</span>
                      ) : (
                        formatDecimalString(line.po_amount)
                      )}
                    </td>
                    <td className={`ledger-num${highlight}`}>
                      {line.receipt_qty === null ? (
                        <span className="ledger-missing">{missingLabel(line, "receiptQty")}</span>
                      ) : (
                        formatDecimalString(line.receipt_qty)
                      )}
                    </td>
                    <td className={`ledger-num${highlight}`}>
                      {line.receipt_amount === null ? (
                        <span className="ledger-missing">Not supplied</span>
                      ) : (
                        formatDecimalString(line.receipt_amount)
                      )}
                    </td>
                    <td className={`ledger-num${deltaBg}`}>
                      {line.unit_price_pct_delta === null ? (
                        <span className="ledger-missing">{deltaMissingLabel(line)}</span>
                      ) : (
                        <SignedValue value={line.unit_price_pct_delta} suffix="%" />
                      )}
                    </td>
                    <td className={`ledger-num${deltaBg}`}>
                      {line.amount_delta === null ? (
                        <span className="ledger-missing">{deltaMissingLabel(line)}</span>
                      ) : (
                        <SignedValue value={line.amount_delta} suffix={` ${currency}`} />
                      )}
                    </td>
                    <td className={`ledger-num${deltaBg}`}>
                      {line.received_qty_delta === null ? (
                        <span className="ledger-missing">{deltaMissingLabel(line)}</span>
                      ) : (
                        <SignedValue value={line.received_qty_delta} />
                      )}
                    </td>
                    <td className={`ledger-left${deltaBg}`}>
                      <div className="ledger-verdict">
                        <span className="badge badge-muted mono">{line.verdict}</span>
                        <span className="small muted mono">{line.evidence_status}</span>
                        {line.linked_clause_id ? (
                          <>
                            <span className="small">
                              <FileText size={12} aria-hidden="true" /> Clause{" "}
                              <span className="mono">{line.linked_clause_id}</span>
                            </span>
                            <button
                              type="button"
                              className="link-button"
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
              <td colSpan={4} className="ledger-num">
                <MoneyValue value={summary.invoice_total} currency={currency} />
              </td>
            </tr>
            <tr>
              <th scope="row" colSpan={9}>
                Matched payable total ({currency})
              </th>
              <td colSpan={4} className="ledger-num">
                <MoneyValue value={summary.matched_payable_total} currency={currency} />
              </td>
            </tr>
            <tr>
              <th scope="row" colSpan={9}>
                Variance amount ({currency}, signed)
              </th>
              <td colSpan={4} className="ledger-num">
                {summary.variance_amount === null ? (
                  <span className="ledger-missing">MISSING_EVIDENCE</span>
                ) : (
                  `${formatSignedDecimalString(summary.variance_amount)} ${currency}`
                )}
              </td>
            </tr>
          </tfoot>
        </table>
      </div>
      <p className="small muted">
        Receipt amount appears only when supplied by the backend (otherwise Not supplied).
        Subtotal, taxes and fees are shown only when supplied by server evidence; unit-price
        percentage, amount delta and received-quantity delta are separate measures and zero
        baselines are marked NOT_APPLICABLE.
      </p>
    </section>
  );
}
