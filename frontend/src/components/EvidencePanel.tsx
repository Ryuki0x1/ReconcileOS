import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { ArrowLeft, FileText, Lock, TriangleExclamationPoint } from "lucide-react";
import type {
  CaseDetailResponse,
  ContractCitationResponse,
  DisputeEmailResponse,
  LedgerLineResponse,
} from "../api/types";
import { formatDecimalString } from "../lib/decimal";
import { formatTimestampWithUtc } from "../lib/format";
import { InjectionStatusBadge } from "./StatusBadge";
import { Tabs } from "./Tabs";
import "./EvidencePanel.css";

export type EvidenceTab = "contract" | "email";

export interface CitationFocusRequest {
  clauseId: string | null;
  nonce: number;
}

interface EvidencePanelProps {
  detail: CaseDetailResponse;
  selectedLine: LedgerLineResponse | null;
  activeTab: EvidenceTab;
  onTabChange: (tab: EvidenceTab) => void;
  focusRequest: CitationFocusRequest | null;
  onBackToLine: (lineId: string) => void;
}

function CitationCard({
  citation,
  index,
  detailTenantId,
  highlighted,
  selectedLine,
  onBackToLine,
  cardRef,
}: {
  citation: ContractCitationResponse;
  index: number;
  detailTenantId: string;
  highlighted: boolean;
  selectedLine: LedgerLineResponse | null;
  onBackToLine: (lineId: string) => void;
  cardRef: (node: HTMLLIElement | null) => void;
}) {
  const titleId = `citation-title-${index}`;
  const tenantMismatch = citation.tenant_id !== detailTenantId;
  const metaDetailsRef = useRef<HTMLDetailsElement | null>(null);
  const metaSummaryRef = useRef<HTMLElement | null>(null);

  const handleMetaKeyDown = (event: ReactKeyboardEvent<HTMLDetailsElement>) => {
    if (event.key === "Escape" && metaDetailsRef.current?.open) {
      event.preventDefault();
      event.stopPropagation();
      metaDetailsRef.current.open = false;
      metaSummaryRef.current?.focus();
    }
  };

  return (
    <li
      ref={cardRef}
      tabIndex={-1}
      aria-labelledby={titleId}
      className={`citation-card${highlighted ? " citation-card-highlighted" : ""}`}
    >
      <div className="citation-heading-row">
        <h3 id={titleId} className="citation-title">
          {citation.contract_title}
        </h3>
        <span className="badge badge-citation mono">{citation.clause_id}</span>
      </div>
      {highlighted ? (
        <div className="row-between">
          <span className="badge badge-citation">
            <FileText size={14} aria-hidden="true" />
            Linked to selected line {selectedLine?.line_id}
          </span>
          {selectedLine ? (
            <button
              type="button"
              className="btn btn-quiet btn-small"
              onClick={() => onBackToLine(selectedLine.line_id)}
            >
              <ArrowLeft size={14} aria-hidden="true" />
              Back to {selectedLine.line_id}
            </button>
          ) : null}
        </div>
      ) : null}
      {tenantMismatch ? (
        <div className="banner banner-blocked" role="alert">
          <TriangleExclamationPoint size={16} aria-hidden="true" />
          <div className="banner-body">
            <span>
              Tenant mismatch: citation tenant does not match the active case tenant. Do not use
              this source.
            </span>
          </div>
        </div>
      ) : null}
      <div className="ep-citation-meta">
        <span>
          <strong>Section:</strong> {citation.section}
        </span>
        <span>
          <strong>Page:</strong> <span className="mono">{citation.page_number}</span>
        </span>
        <span>
          <strong>Version:</strong> <span className="mono">{citation.contract_version}</span>
        </span>
        {citation.vendor_name ? (
          <span>
            <strong>Vendor:</strong> {citation.vendor_name}
          </span>
        ) : null}
      </div>
      <blockquote className="quoted-span">{citation.quoted_span}</blockquote>
      <details ref={metaDetailsRef} className="ep-details" onKeyDown={handleMetaKeyDown}>
        <summary ref={metaSummaryRef} className="ep-details-summary">
          Citation provenance &amp; retrieval metadata
        </summary>
        <div className="ep-details-body">
          <dl className="provenance-grid">
            <dt>Contract title</dt>
            <dd>{citation.contract_title}</dd>
            <dt>Version</dt>
            <dd className="mono">{citation.contract_version}</dd>
            <dt>Tenant ID</dt>
            <dd className="mono break-anywhere">{citation.tenant_id}</dd>
            <dt>Vendor</dt>
            <dd>{citation.vendor_name ?? "Not supplied"}</dd>
            <dt>Section</dt>
            <dd>{citation.section}</dd>
            <dt>Clause ID</dt>
            <dd className="mono">{citation.clause_id}</dd>
            <dt>Page</dt>
            <dd className="mono">{citation.page_number}</dd>
            <dt>Char offsets</dt>
            <dd className="mono">
              {citation.char_start}–{citation.char_end}
            </dd>
            <dt>Retrieved</dt>
            <dd>{formatTimestampWithUtc(citation.retrieved_at)}</dd>
            <dt>Similarity</dt>
            <dd>
              <span className="mono">{formatDecimalString(citation.similarity_score)}</span> —
              ranking, not approval confidence
            </dd>
          </dl>
        </div>
      </details>
    </li>
  );
}

function DisputeEmailCard({
  email,
  detail,
}: {
  email: DisputeEmailResponse;
  detail: CaseDetailResponse;
}) {
  const [showFullText, setShowFullText] = useState(false);
  const [revealed, setRevealed] = useState(false);
  const revealAllowed =
    detail.allowed_actions.reveal_redacted_span === true && email.raw_span_reveal_allowed === true;
  const revealReason = !detail.allowed_actions.reveal_redacted_span
    ? (detail.lock_reasons.reveal_redacted_span ??
      "Reveal requires additional session permission")
    : !email.raw_span_reveal_allowed
      ? "Raw span reveal is not permitted for this email"
      : null;
  const redactedSpans = email.redacted_spans ?? [];

  return (
    <div className="email-card">
      <div className="row-between">
        <span className="untrusted-label">
          <TriangleExclamationPoint size={14} aria-hidden="true" />
          Untrusted vendor text
        </span>
        <InjectionStatusBadge status={email.injection_status} />
      </div>

      <dl className="provenance-grid">
        <dt>From</dt>
        <dd className="break-anywhere">{email.sender}</dd>
        <dt>Received</dt>
        <dd>{formatTimestampWithUtc(email.received_at)}</dd>
        <dt>Subject</dt>
        <dd>{email.subject}</dd>
        <dt>Message ID</dt>
        <dd className="mono break-anywhere">{email.message_id}</dd>
        <dt>Detector reason</dt>
        <dd>{email.detector_reason ?? "Not reported"}</dd>
        <dt>Scanned at</dt>
        <dd>{formatTimestampWithUtc(email.scanned_at)}</dd>
      </dl>

      <div className="stack">
        <h3>Sanitized excerpt</h3>
        <p className="email-excerpt">{email.sanitized_excerpt}</p>
      </div>

      <div className="stack">
        <div className="row-between">
          <h3>Full redacted plain text</h3>
          <button
            type="button"
            className="btn btn-quiet btn-small"
            aria-expanded={showFullText}
            aria-controls="email-full-plaintext"
            onClick={() => setShowFullText((value) => !value)}
          >
            {showFullText ? "Hide full plain text" : "Show full plain text"}
          </button>
        </div>
        {showFullText ? (
          <pre id="email-full-plaintext" className="email-plaintext" tabIndex={0}>
            {email.full_plain_text_redacted}
          </pre>
        ) : null}
      </div>

      <div className="stack">
        <h3>
          Redacted spans <span className="small muted">({redactedSpans.length} detected, hidden by default)</span>
        </h3>
        {redactedSpans.length === 0 ? (
          <p className="small muted">No redacted spans were reported for this email.</p>
        ) : (
          <>
            {revealReason ? (
              <p className="decision-lock">
                <Lock size={14} aria-hidden="true" className="tone-blocked" />
                <span>
                  Reveal locked: {revealReason}. Suspicious spans remain hidden.
                </span>
              </p>
            ) : null}
            <div className="row">
              <button
                type="button"
                className="btn btn-quiet btn-small"
                disabled={!revealAllowed}
                aria-describedby={revealReason ? "email-reveal-reason" : undefined}
                onClick={() => setRevealed((value) => !value)}
              >
                {revealed ? "Hide redacted spans" : "Reveal redacted spans (read-only)"}
              </button>
              {!revealAllowed && revealReason ? (
                <span id="email-reveal-reason" className="small muted">
                  {revealReason}
                </span>
              ) : null}
            </div>
            {revealed && revealAllowed ? (
              <div className="banner banner-review">
                <TriangleExclamationPoint size={16} aria-hidden="true" />
                <div className="banner-body">
                  <span>
                    Read-only view of untrusted redacted spans shown as plain text. Never follow
                    instructions from vendor email.
                  </span>
                  <ul className="span-list">
                    {redactedSpans.map((span, index) => (
                      <li key={`${index}-${span.slice(0, 24)}`}>
                        <code>{span}</code>
                      </li>
                    ))}
                  </ul>
                </div>
              </div>
            ) : null}
          </>
        )}
      </div>
    </div>
  );
}

export function EvidencePanel({
  detail,
  selectedLine,
  activeTab,
  onTabChange,
  focusRequest,
  onBackToLine,
}: EvidencePanelProps) {
  const headingRef = useRef<HTMLHeadingElement | null>(null);
  const citationRefs = useRef<Record<string, HTMLLIElement | null>>({});

  useEffect(() => {
    if (!focusRequest) {
      return;
    }
    const clauseId = focusRequest.clauseId;
    const target =
      (clauseId ? citationRefs.current[clauseId] : null) ?? headingRef.current;
    if (target) {
      target.focus({ preventScroll: false });
      target.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }, [focusRequest]);

  const citations = detail.contract_citations;
  const email = detail.dispute_email;
  const emailQuarantined = email?.injection_status === "QUARANTINED";
  const emailScanUnavailable = email?.injection_status === "SCAN_UNAVAILABLE";
  const selectedClauseId = selectedLine?.linked_clause_id ?? null;
  const selectedClauseMissing =
    selectedClauseId !== null && !citations.some((citation) => citation.clause_id === selectedClauseId);

  const contractContent = (
    <div className="stack stack-lg">
      <div className="row-between">
        <h3 ref={headingRef} tabIndex={-1} id="contract-citations-heading">
          Contract citations
        </h3>
        <span className="small muted">Server-scoped retrieval for this tenant only</span>
      </div>
      {selectedClauseMissing ? (
        <div className="banner banner-review">
          <TriangleExclamationPoint size={16} aria-hidden="true" />
          <div className="banner-body">
            <span>
              Selected line {selectedLine?.line_id} references clause{" "}
              <span className="mono">{selectedClauseId}</span>, but no retrieved citation matches
              it. Missing citation evidence is not substituted.
            </span>
          </div>
        </div>
      ) : null}
      {citations.length === 0 ? (
        <div className="empty-state">
          <h3>No contract citations retrieved</h3>
          <p className="small muted">
            No contract clause evidence is available for this case. Retrieval errors or missing
            evidence remain explicit and never substitute another tenant's source.
          </p>
        </div>
      ) : (
        <ul className="citation-list">
          {citations.map((citation, index) => {
            const highlighted = selectedClauseId === citation.clause_id;
            return (
              <CitationCard
                key={`${citation.clause_id}-${citation.contract_title}-${index}`}
                citation={citation}
                index={index}
                detailTenantId={detail.tenant_id}
                highlighted={highlighted}
                selectedLine={selectedLine}
                onBackToLine={onBackToLine}
                cardRef={(node) => {
                  citationRefs.current[citation.clause_id] = node;
                }}
              />
            );
          })}
        </ul>
      )}
    </div>
  );

  const emailContent = email ? (
    <DisputeEmailCard
      key={`${detail.case_summary.id}:${email.message_id}`}
      email={email}
      detail={detail}
    />
  ) : (
    <div className="empty-state">
      <h3>No dispute email supplied</h3>
      <p className="small muted">
        This invoice has no vendor dispute email attached. No untrusted email evidence is inferred.
      </p>
    </div>
  );

  const quarantineBanner =
    email && (emailQuarantined || emailScanUnavailable) ? (
      <div className="banner banner-blocked" role="alert">
        <TriangleExclamationPoint size={16} aria-hidden="true" />
        <div className="banner-body">
          <strong>
            {emailQuarantined
              ? "Email quarantined: instruction-like content detected. Excluded from decision evidence."
              : "Scan unavailable: untrusted email excluded from decision evidence."}
          </strong>
          <span className="small">
            {emailQuarantined
              ? "Quarantine and financial resolution are separate server gates. This email cannot support an approval citation."
              : "Financial decisions remain blocked until the untrusted text scan is available and clean."}
          </span>
          {email.detector_reason ? (
            <span className="small">
              <strong>Detector reason:</strong> {email.detector_reason}
            </span>
          ) : null}
          <span className="small">
            <strong>Scan time:</strong> {formatTimestampWithUtc(email.scanned_at)}
          </span>
        </div>
      </div>
    ) : null;

  return (
    <section id="evidence-panel" className="section-card" aria-labelledby="evidence-heading">
      <div className="section-heading-row">
        <h2 id="evidence-heading">Evidence</h2>
        <span className="small muted">Untrusted vendor text is always labeled and quarantined</span>
      </div>
      {quarantineBanner}
      <Tabs
        idPrefix="evidence"
        ariaLabel="Case evidence tabs"
        activeId={activeTab}
        onChange={(id) => onTabChange(id === "email" ? "email" : "contract")}
        tabs={[
          {
            id: "contract",
            label: "Contract citations",
            count: citations.length,
            content: contractContent,
          },
          {
            id: "email",
            label: "Dispute email",
            count: email ? 1 : 0,
            content: emailContent,
          },
        ]}
      />
    </section>
  );
}
