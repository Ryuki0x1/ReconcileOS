import { useCallback, useEffect, useRef, useState } from "react";
import { ListFilter, PanelRightOpen, RefreshCw, TriangleExclamationPoint } from "lucide-react";
import type { ApiClient } from "../api/client";
import { ApiError, isRequestAborted } from "../api/client";
import type {
  CaseDecisionRequest,
  CaseDetailResponse,
  DemoTokenResponse,
  LedgerLineResponse,
} from "../api/types";
import { createLinkedAbort } from "../lib/abort";
import {
  decisionIntentKey,
  type DecisionFeedbackState,
  type UnresolvedDecisionIntent,
} from "../lib/decisionIntent";
import { apiErrorDetailText } from "../lib/format";
import { useCaseQueue } from "../hooks/useCaseQueue";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { ActionsAside } from "../components/ActionsAside";
import { EvidencePanel, type CitationFocusRequest, type EvidenceTab } from "../components/EvidencePanel";
import { MatchLedger } from "../components/MatchLedger";
import { Modal } from "../components/Modal";
import { QueuePanel } from "../components/QueuePanel";
import { Timeline } from "../components/Timeline";
import { ScrollProgress } from "../components/ui/magic/scroll-progress";

export interface OpenCaseRequest {
  caseId: string;
  nonce: number;
}

interface WorkbenchViewProps {
  api: ApiClient;
  session: DemoTokenResponse;
  contextEpoch: number;
  contextSignal: AbortSignal;
  isContextCurrent: (epoch: number, signal?: AbortSignal) => boolean;
  unresolvedIntents: Record<string, UnresolvedDecisionIntent>;
  decisionFeedback: Record<string, DecisionFeedbackState>;
  caseRefreshNonce: number;
  onSubmitDecision: (
    caseId: string,
    payload: CaseDecisionRequest,
    idempotencyKey: string,
  ) => void;
  onRetryDecision: (caseId: string) => void;
  onClearDecisionError: (caseId: string) => void;
  onClearUnresolvedIntent: (key: string) => void;
  openCaseRequest: OpenCaseRequest | null;
}

function WorkspaceSkeleton() {
  return (
    <div className="stack stack-lg" aria-busy="true" aria-label="Loading case detail">
      <div className="section-card">
        <div className="skeleton-inline" aria-hidden="true">
          <div className="skeleton-line" style={{ width: "55%", height: 20 }} />
          <div className="skeleton-line" style={{ width: "35%" }} />
          <div className="skeleton-line" style={{ width: "100%" }} />
          <div className="skeleton-line" style={{ width: "80%" }} />
          <div className="skeleton-line" style={{ width: "65%" }} />
        </div>
        <span className="small muted">Loading case, ledger and evidence...</span>
      </div>
      <div className="section-card">
        <div className="skeleton-inline" aria-hidden="true">
          <div className="skeleton-line" style={{ width: "40%", height: 18 }} />
          <div className="skeleton-line" style={{ width: "100%", height: 96 }} />
        </div>
      </div>
      <div className="section-card">
        <div className="skeleton-inline" aria-hidden="true">
          <div className="skeleton-line" style={{ width: "45%", height: 18 }} />
          <div className="skeleton-line" style={{ width: "90%" }} />
          <div className="skeleton-line" style={{ width: "75%" }} />
        </div>
      </div>
    </div>
  );
}

export function WorkbenchView({
  api,
  session,
  contextEpoch,
  contextSignal,
  isContextCurrent,
  unresolvedIntents,
  decisionFeedback,
  caseRefreshNonce,
  onSubmitDecision,
  onRetryDecision,
  onClearDecisionError,
  onClearUnresolvedIntent,
  openCaseRequest,
}: WorkbenchViewProps) {
  const isWide = useMediaQuery("(min-width: 1440px)");
  const isNarrow = useMediaQuery("(max-width: 1024px)");

  const [refreshToken, setRefreshToken] = useState(0);
  const queue = useCaseQueue(
    api,
    contextSignal,
    refreshToken,
    contextEpoch,
    isContextCurrent,
  );

  const [selectedCaseId, setSelectedCaseId] = useState<string | null>(() => {
    if (typeof window === "undefined") {
      return null;
    }
    return new URLSearchParams(window.location.search).get("case");
  });
  const [detail, setDetail] = useState<CaseDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [detailReloadNonce, setDetailReloadNonce] = useState(0);
  const [caseDetailLoadedRefreshToken, setCaseDetailLoadedRefreshToken] = useState(-1);
  const loadedCaseIdRef = useRef<string | null>(null);
  const effectiveRefreshToken = caseRefreshNonce;

  const [selectedLineId, setSelectedLineId] = useState<string | null>(null);
  const [evidenceTab, setEvidenceTab] = useState<EvidenceTab>("contract");
  const [citationFocusRequest, setCitationFocusRequest] = useState<CitationFocusRequest | null>(null);
  const [ledgerAnnouncement, setLedgerAnnouncement] = useState("");
  const citationNonceRef = useRef(0);
  const citationOriginRef = useRef<{
    caseId: string;
    lineId: string;
    element: HTMLElement | null;
  } | null>(null);
  const prevDetailRef = useRef<{ caseId: string; lineIds: Set<string> } | null>(null);
  const focusScopeRef = useRef<"evidence" | "ledger" | null>(null);
  const focusedLedgerLineIdRef = useRef<string | null>(null);

  const [shortcutsEnabled, setShortcutsEnabled] = useState(true);
  const [helpOpen, setHelpOpen] = useState(false);
  const [queueOpen, setQueueOpen] = useState(false);
  const [asideOpen, setAsideOpen] = useState(false);

  const lastOpenCaseNonceRef = useRef<number | null>(null);
  const lastCaseRefreshNonceRef = useRef(caseRefreshNonce);

  useEffect(() => {
    if (lastCaseRefreshNonceRef.current === caseRefreshNonce) {
      return;
    }
    lastCaseRefreshNonceRef.current = caseRefreshNonce;
    setRefreshToken((value) => value + 1);
    setDetailReloadNonce((value) => value + 1);
  }, [caseRefreshNonce]);

  useEffect(() => {
    if (!isNarrow) {
      setQueueOpen(false);
    }
  }, [isNarrow]);

  useEffect(() => {
    if (isWide) {
      setAsideOpen(false);
    }
  }, [isWide]);

  useEffect(() => {
    const handleFocusIn = (event: FocusEvent) => {
      const target = event.target;
      if (!(target instanceof Element)) {
        focusScopeRef.current = null;
        focusedLedgerLineIdRef.current = null;
        return;
      }
      const evidenceEl = document.getElementById("evidence-panel");
      if (evidenceEl && evidenceEl.contains(target)) {
        focusScopeRef.current = "evidence";
        focusedLedgerLineIdRef.current = null;
        return;
      }
      const ledgerEl = document.getElementById("ledger-section");
      if (ledgerEl && ledgerEl.contains(target)) {
        focusScopeRef.current = "ledger";
        const lineControl = target.closest("[data-line-id]");
        focusedLedgerLineIdRef.current = lineControl?.getAttribute("data-line-id") ?? null;
        return;
      }
      focusScopeRef.current = null;
      focusedLedgerLineIdRef.current = null;
    };
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) {
        focusScopeRef.current = null;
        focusedLedgerLineIdRef.current = null;
        return;
      }
      const evidenceEl = document.getElementById("evidence-panel");
      const ledgerEl = document.getElementById("ledger-section");
      if (evidenceEl?.contains(target) || ledgerEl?.contains(target)) {
        return;
      }
      focusScopeRef.current = null;
      focusedLedgerLineIdRef.current = null;
    };
    document.addEventListener("focusin", handleFocusIn, true);
    document.addEventListener("pointerdown", handlePointerDown, true);
    return () => {
      document.removeEventListener("focusin", handleFocusIn, true);
      document.removeEventListener("pointerdown", handlePointerDown, true);
    };
  }, []);

  useEffect(() => {
    if (openCaseRequest && lastOpenCaseNonceRef.current !== openCaseRequest.nonce) {
      lastOpenCaseNonceRef.current = openCaseRequest.nonce;
      setSelectedCaseId(openCaseRequest.caseId);
      setDetail(null);
      setDetailError(null);
      setDetailLoading(true);
      setSelectedLineId(null);
      setEvidenceTab("contract");
      setCitationFocusRequest(null);
      setLedgerAnnouncement("");
      citationOriginRef.current = null;
      prevDetailRef.current = null;
      focusScopeRef.current = null;
      focusedLedgerLineIdRef.current = null;
      setRefreshToken((value) => value + 1);
      setQueueOpen(false);
      setAsideOpen(false);
    }
  }, [openCaseRequest]);

  useEffect(() => {
    if (selectedCaseId === null && !queue.loading && queue.items.length > 0) {
      setSelectedCaseId(queue.items[0].id);
    }
  }, [queue.items, queue.loading, selectedCaseId]);

  useEffect(() => {
    if (!selectedCaseId) {
      loadedCaseIdRef.current = null;
      setDetail(null);
      setDetailLoading(false);
      setDetailError(null);
      setCaseDetailLoadedRefreshToken(-1);
      return;
    }
    let active = true;
    const epoch = contextEpoch;
    const linked = createLinkedAbort(contextSignal);
    const requestCaseId = selectedCaseId;
    const requestRefreshToken = effectiveRefreshToken;
    const isNewCase = loadedCaseIdRef.current !== selectedCaseId;
    loadedCaseIdRef.current = selectedCaseId;
    if (isNewCase) {
      setDetail(null);
    }
    setDetailLoading(true);
    setDetailError(null);
    setCaseDetailLoadedRefreshToken(-1);
    api
      .getCase(requestCaseId, { signal: linked.controller.signal })
      .then((response) => {
        if (!active || !isContextCurrent(epoch, linked.controller.signal)) {
          return;
        }
        setDetail(response);
        setCaseDetailLoadedRefreshToken(requestRefreshToken);
        setDetailLoading(false);
      })
      .catch((caught: unknown) => {
        if (!active || isRequestAborted(caught) || !isContextCurrent(epoch, linked.controller.signal)) {
          return;
        }
        setCaseDetailLoadedRefreshToken(-1);
        setDetailLoading(false);
        if (caught instanceof ApiError) {
          const detailText = apiErrorDetailText(caught.body.detail);
          setDetailError(
            `${caught.body.message}${detailText ? ` ${detailText}` : ""}${
              caught.body.correlation_id ? ` (correlation ${caught.body.correlation_id})` : ""
            }`,
          );
        } else {
          setDetailError("Unable to load case detail.");
        }
      });
    return () => {
      active = false;
      linked.controller.abort();
      linked.cleanup();
    };
  }, [api, contextEpoch, contextSignal, isContextCurrent, selectedCaseId, refreshToken, detailReloadNonce]);

  const handleSelectCase = useCallback(
    (caseId: string) => {
      if (caseId !== selectedCaseId) {
        setSelectedCaseId(caseId);
        setDetail(null);
        setDetailError(null);
        setDetailLoading(true);
        setSelectedLineId(null);
        setEvidenceTab("contract");
        setCitationFocusRequest(null);
        setLedgerAnnouncement("");
        citationOriginRef.current = null;
        prevDetailRef.current = null;
        focusScopeRef.current = null;
        focusedLedgerLineIdRef.current = null;
      }
      if (isNarrow) {
        setQueueOpen(false);
      }
    },
    [isNarrow, selectedCaseId],
  );

  const handleCaseChanged = useCallback(() => {
    setRefreshToken((value) => value + 1);
  }, []);

  const actorSub = session.actor.sub;
  const unresolvedIntentKey = detail
    ? decisionIntentKey(session.tenant.id, actorSub, detail.case_summary.id)
    : null;
  const unresolvedIntent =
    unresolvedIntentKey !== null ? (unresolvedIntents[unresolvedIntentKey] ?? null) : null;
  const currentDecisionFeedback =
    unresolvedIntentKey !== null ? (decisionFeedback[unresolvedIntentKey] ?? null) : null;

  const handleClearUnresolvedIntent = useCallback(() => {
    if (unresolvedIntentKey !== null) {
      onClearUnresolvedIntent(unresolvedIntentKey);
    }
  }, [onClearUnresolvedIntent, unresolvedIntentKey]);

  const focusLedgerHeadingForRemovedLine = useCallback((lineId: string) => {
    const heading = document.getElementById("ledger-heading");
    if (heading) {
      heading.focus({ preventScroll: false });
      heading.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
    setLedgerAnnouncement(
      `Line ${lineId} is no longer available after refresh. Focus moved to the three-way match ledger.`,
    );
    focusScopeRef.current = null;
    focusedLedgerLineIdRef.current = null;
  }, []);

  useEffect(() => {
    if (!detail) {
      if (!selectedCaseId) {
        prevDetailRef.current = null;
        citationOriginRef.current = null;
      }
      return;
    }
    const currentCaseId = detail.case_summary.id;
    const currentLineIds = new Set(detail.ledger_lines.map((line) => line.line_id));
    const prev = prevDetailRef.current;

    if (prev && prev.caseId === currentCaseId) {
      const origin = citationOriginRef.current;
      const originRemoved = Boolean(
        origin &&
          origin.caseId === currentCaseId &&
          prev.lineIds.has(origin.lineId) &&
          !currentLineIds.has(origin.lineId),
      );
      if (origin && (origin.caseId !== currentCaseId || !currentLineIds.has(origin.lineId))) {
        citationOriginRef.current = null;
      }

      const selectedLineRemoved =
        selectedLineId !== null &&
        prev.lineIds.has(selectedLineId) &&
        !currentLineIds.has(selectedLineId);
      const focusedLedgerLineId = focusedLedgerLineIdRef.current;
      const focusedLedgerLineRemoved =
        focusedLedgerLineId !== null &&
        prev.lineIds.has(focusedLedgerLineId) &&
        !currentLineIds.has(focusedLedgerLineId);

      if (selectedLineRemoved || focusedLedgerLineRemoved || originRemoved) {
        const active = document.activeElement;
        const evidenceEl = document.getElementById("evidence-panel");
        const focusLost =
          !active ||
          active === document.body ||
          active === document.documentElement ||
          !document.contains(active);
        const wasInEvidence =
          selectedLineRemoved &&
          focusScopeRef.current === "evidence" &&
          (focusLost || Boolean(evidenceEl?.contains(active)));
        const wasOnRemovedLedgerLine =
          focusedLedgerLineRemoved &&
          focusScopeRef.current === "ledger" &&
          focusLost;

        if (selectedLineRemoved) {
          setSelectedLineId(null);
        }

        if (wasOnRemovedLedgerLine && focusedLedgerLineId) {
          focusLedgerHeadingForRemovedLine(focusedLedgerLineId);
        } else if (wasInEvidence && selectedLineId) {
          focusLedgerHeadingForRemovedLine(selectedLineId);
        } else {
          if (focusedLedgerLineRemoved) {
            focusedLedgerLineIdRef.current = null;
          }
          const removedLineId = focusedLedgerLineRemoved
            ? focusedLedgerLineId
            : selectedLineRemoved
              ? selectedLineId
              : origin?.lineId ?? null;
          if (removedLineId) {
            setLedgerAnnouncement(`Line ${removedLineId} is no longer available after refresh.`);
          }
        }
      }
    }

    prevDetailRef.current = { caseId: currentCaseId, lineIds: currentLineIds };
  }, [detail, focusLedgerHeadingForRemovedLine, selectedCaseId, selectedLineId]);

  const handleOpenCitation = useCallback(
    (line: LedgerLineResponse, origin?: HTMLButtonElement | null) => {
      const caseId = detail?.case_summary.id ?? selectedCaseId ?? "";
      citationOriginRef.current = {
        caseId,
        lineId: line.line_id,
        element: origin ?? null,
      };
      setLedgerAnnouncement("");
      setSelectedLineId(line.line_id);
      setEvidenceTab("contract");
      citationNonceRef.current += 1;
      setCitationFocusRequest({
        clauseId: line.linked_clause_id,
        nonce: citationNonceRef.current,
      });
    },
    [detail?.case_summary.id, selectedCaseId],
  );

  const handleBackToLine = useCallback(
    (lineId: string) => {
      const currentCaseId = detail?.case_summary.id ?? selectedCaseId ?? "";
      const lineExists = Boolean(
        detail?.ledger_lines.some((line) => line.line_id === lineId),
      );
      if (!lineExists) {
        setSelectedLineId(null);
        if (citationOriginRef.current?.lineId === lineId) {
          citationOriginRef.current = null;
        }
        focusLedgerHeadingForRemovedLine(lineId);
        return;
      }

      setSelectedLineId(lineId);
      const origin = citationOriginRef.current;
      if (
        origin &&
        origin.caseId === currentCaseId &&
        origin.lineId === lineId &&
        origin.element &&
        document.contains(origin.element)
      ) {
        origin.element.focus({ preventScroll: false });
        origin.element.scrollIntoView({ block: "nearest", inline: "nearest" });
        return;
      }
      const citationButton = document.getElementById(`line-citation-${lineId}`);
      if (citationButton) {
        citationButton.focus({ preventScroll: false });
        citationButton.scrollIntoView({ block: "nearest", inline: "nearest" });
        return;
      }
      const inspectButton = document.getElementById(`line-inspect-${lineId}`);
      if (inspectButton) {
        inspectButton.focus({ preventScroll: false });
        inspectButton.scrollIntoView({ block: "nearest", inline: "nearest" });
        setLedgerAnnouncement(
          `Citation link for line ${lineId} is no longer available. Focus moved to line ${lineId}.`,
        );
        return;
      }
      focusLedgerHeadingForRemovedLine(lineId);
    },
    [detail, focusLedgerHeadingForRemovedLine, selectedCaseId],
  );

  const handleSelectLine = useCallback((lineId: string) => {
    setLedgerAnnouncement("");
    setSelectedLineId(lineId);
  }, []);

  const openHelp = useCallback(() => {
    setQueueOpen(false);
    setAsideOpen(false);
    setHelpOpen(true);
  }, []);

  const openQueueDrawer = () => {
    setAsideOpen(false);
    setQueueOpen(true);
  };

  const openAsideDrawer = () => {
    setQueueOpen(false);
    setAsideOpen(true);
  };

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        event.ctrlKey ||
        event.metaKey ||
        event.isComposing
      ) {
        return;
      }
      const target = event.target;
      if (
        target instanceof Element &&
        target.closest(
          "input, textarea, select, [contenteditable]:not([contenteditable='false'])",
        )
      ) {
        return;
      }
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) {
        return;
      }
      if (event.altKey && event.shiftKey && event.key.toLowerCase() === "a") {
        event.preventDefault();
        if (isWide) {
          document.getElementById("actions-aside-heading")?.focus();
        } else {
          setQueueOpen(false);
          setAsideOpen(true);
        }
        return;
      }
      if (!event.altKey && !event.shiftKey && event.key === "?") {
        event.preventDefault();
        openHelp();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isWide, openHelp]);

  const selectedLine =
    detail?.ledger_lines.find((line) => line.line_id === selectedLineId) ?? null;

  const queueSummary = (() => {
    if (queue.validationError) {
      return "Fix filter validation";
    }
    if (queue.loading) {
      return "Loading cases";
    }
    if (!queue.data) {
      return "Queue unavailable";
    }
    if (!queue.hasActiveFilters) {
      return `All cases · ${queue.data.total} total`;
    }
    const parts: string[] = [];
    if (queue.filters.statuses.length > 0) {
      parts.push(`${queue.filters.statuses.length} status filter${queue.filters.statuses.length === 1 ? "" : "s"}`);
    }
    if (queue.filters.currency) {
      parts.push(queue.filters.currency);
    }
    if (queue.filters.minVariance || queue.filters.maxVariance) {
      parts.push("variance range");
    }
    if (queue.filters.slaFilter !== "all") {
      parts.push(queue.filters.slaFilter === "overdue" ? "overdue" : "due soon");
    }
    if (queue.filters.injectionOnly) {
      parts.push("injection flagged");
    }
    if (queue.filters.sort !== "sla_asc") {
      parts.push(queue.filters.sort === "variance_desc" ? "variance sort" : "updated sort");
    }
    return `${parts.join(" · ") || "Filtered"} · ${queue.data.total} matching`;
  })();

  const queuePanelProps = {
    queue,
    selectedCaseId,
    onSelectCase: handleSelectCase,
    shortcutsEnabled,
    onToggleShortcuts: setShortcutsEnabled,
    onOpenShortcutsHelp: openHelp,
  };

  return (
    <div className="workbench-view">
      {isWide ? <ScrollProgress className="ros-scroll-progress" aria-hidden="true" /> : null}
      {isNarrow ? (
        <div className="workbench-mobile-bar">
          <button
            type="button"
            className="btn"
            aria-haspopup="dialog"
            onClick={openQueueDrawer}
          >
            <ListFilter size={16} aria-hidden="true" />
            Exception queue{queue.data ? ` (${queue.data.total})` : ""}
          </button>
          <span className="small muted grow">{queueSummary}</span>
        </div>
      ) : null}

      <div className="workbench">
        {!isNarrow ? (
          <aside className="queue-column" aria-label="Exception queue">
            <QueuePanel
              {...queuePanelProps}
              idPrefix="queue"
              allowKeyboardShortcuts={shortcutsEnabled}
            />
          </aside>
        ) : null}

        <div className="workspace-column">
          <p className="visually-hidden" role="status" aria-live="polite">
            {ledgerAnnouncement}
          </p>
          {!isWide ? (
            <div className="workbench-toolbar">
              <div className="small muted workbench-toolbar-title">
                {selectedCaseId && detail ? "Case workspace" : "Workspace"}
              </div>
              <button
                type="button"
                className="btn"
                aria-haspopup="dialog"
                onClick={openAsideDrawer}
              >
                <PanelRightOpen size={16} aria-hidden="true" />
                Actions &amp; audit
              </button>
            </div>
          ) : null}

          {detailError && detail ? (
            <div className="banner banner-blocked" role="alert">
              <TriangleExclamationPoint size={16} aria-hidden="true" />
              <div className="banner-body">
                <strong>Case refresh failed</strong>
                <span className="break-anywhere">{detailError}</span>
                <div>
                  <button
                    type="button"
                    className="btn btn-secondary btn-small"
                    onClick={() => setDetailReloadNonce((value) => value + 1)}
                  >
                    <RefreshCw size={14} aria-hidden="true" />
                    Retry case refresh
                  </button>
                </div>
              </div>
            </div>
          ) : null}

          {!selectedCaseId ? (
            <div className="section-card">
              <div className="empty-state">
                <h1>Select an exception</h1>
                <p className="small muted">
                  Choose a case from the exception queue to inspect the three-way match ledger,
                  linked evidence, execution timeline and permitted actions. If the tenant has no
                  cases, run a demo scenario from the header.
                </p>
              </div>
            </div>
          ) : detailLoading && !detail ? (
            <WorkspaceSkeleton />
          ) : detailError && !detail ? (
            <div className="section-card">
              <div className="banner banner-blocked" role="alert">
                <TriangleExclamationPoint size={16} aria-hidden="true" />
                <div className="banner-body">
                  <strong>Case detail unavailable</strong>
                  <span className="break-anywhere">{detailError}</span>
                  <div>
                    <button
                      type="button"
                      className="btn btn-secondary btn-small"
                      onClick={() => setDetailReloadNonce((value) => value + 1)}
                    >
                      <RefreshCw size={14} aria-hidden="true" />
                      Retry case
                    </button>
                  </div>
                </div>
              </div>
            </div>
          ) : detail ? (
            <>
              {detailLoading ? (
                <p className="small muted" role="status" aria-live="polite">
                  Refreshing case detail...
                </p>
              ) : null}
              <MatchLedger
                detail={detail}
                selectedLineId={selectedLine?.line_id ?? null}
                onSelectLine={handleSelectLine}
                onOpenCitation={handleOpenCitation}
              />
              <EvidencePanel
                detail={detail}
                selectedLine={selectedLine}
                activeTab={evidenceTab}
                onTabChange={setEvidenceTab}
                focusRequest={citationFocusRequest}
                onBackToLine={handleBackToLine}
              />
              <Timeline
                events={detail.timeline_events}
                allowedActionReadAudit={detail.allowed_actions.read_audit}
              />
            </>
          ) : null}
          {!isNarrow ? (
            <footer className="workbench-credits" aria-label="Component credits">
              <span>Open-source UI components</span>
              <span aria-hidden="true">·</span>
              <a href="https://rareui.com" target="_blank" rel="noreferrer">
                Rare UI
              </a>
              <span aria-hidden="true">·</span>
              <a href="https://magicui.design" target="_blank" rel="noreferrer">
                Magic UI
              </a>
            </footer>
          ) : null}
        </div>

        {isWide ? (
          <aside className="aside-column" aria-label="Actions and audit">
            {detail ? (
              <ActionsAside
                api={api}
                detail={detail}
                tenantName={session.tenant.name}
                contextEpoch={contextEpoch}
                contextSignal={contextSignal}
                isContextCurrent={isContextCurrent}
                refreshToken={effectiveRefreshToken}
                caseDetailLoadedRefreshToken={caseDetailLoadedRefreshToken}
                unresolvedIntent={unresolvedIntent}
                decisionFeedback={currentDecisionFeedback}
                onSubmitDecision={onSubmitDecision}
                onRetryDecision={onRetryDecision}
                onClearDecisionError={onClearDecisionError}
                onClearUnresolvedIntent={handleClearUnresolvedIntent}
                onCaseChanged={handleCaseChanged}
              />
            ) : (
              <div className="aside-panel">
                <div className="section-heading-row">
                  <h2 id="actions-aside-heading" tabIndex={-1}>
                    Actions &amp; audit
                  </h2>
                </div>
                <p className="small muted">
                  Select an exception to view decision permissions, confirmation summary and
                  append-only audit history.
                </p>
              </div>
            )}
          </aside>
        ) : null}
      </div>

      {isNarrow && queueOpen ? (
        <Modal
          variant="drawer-queue"
          title="Exception queue"
          titleId="queue-drawer-title"
          onClose={() => setQueueOpen(false)}
        >
          <QueuePanel
            {...queuePanelProps}
            idPrefix="queue-drawer"
            allowKeyboardShortcuts={false}
            inDrawer
          />
        </Modal>
      ) : null}

      {!isWide && asideOpen ? (
        <Modal
          variant="drawer-right"
          title="Actions & audit"
          titleId="actions-drawer-title"
          onClose={() => setAsideOpen(false)}
        >
          {detail ? (
            <ActionsAside
              api={api}
              detail={detail}
              tenantName={session.tenant.name}
              contextEpoch={contextEpoch}
              contextSignal={contextSignal}
              isContextCurrent={isContextCurrent}
              refreshToken={effectiveRefreshToken}
              caseDetailLoadedRefreshToken={caseDetailLoadedRefreshToken}
              unresolvedIntent={unresolvedIntent}
              decisionFeedback={currentDecisionFeedback}
              onSubmitDecision={onSubmitDecision}
              onRetryDecision={onRetryDecision}
              onClearDecisionError={onClearDecisionError}
              onClearUnresolvedIntent={handleClearUnresolvedIntent}
              onCaseChanged={handleCaseChanged}
              showHeading={false}
            />
          ) : (
            <p className="small muted">
              Select an exception to view decision permissions and append-only audit history.
            </p>
          )}
        </Modal>
      ) : null}

      {helpOpen ? (
        <Modal
          variant="center"
          title="Keyboard shortcuts"
          titleId="shortcuts-help-title"
          onClose={() => setHelpOpen(false)}
        >
          <dl className="provenance-grid">
            <dt className="mono">j</dt>
            <dd>Move focus to the next exception queue row (when queue shortcuts are on).</dd>
            <dt className="mono">k</dt>
            <dd>Move focus to the previous exception queue row.</dd>
            <dt className="mono">Enter</dt>
            <dd>Open the focused exception queue row.</dd>
            <dt className="mono">Alt+Shift+A</dt>
            <dd>Focus Actions &amp; audit, or open the tablet/mobile drawer.</dd>
            <dt className="mono">?</dt>
            <dd>Open this shortcut help outside text entry fields.</dd>
            <dt className="mono">Escape</dt>
            <dd>Close the top overlay and restore focus to its opener.</dd>
          </dl>
          <p className="small muted">
            Shortcuts are ignored inside text inputs, selects, textareas, IME composition and open
            dialogs. Queue j/k shortcuts can be disabled from the Exception queue filter panel; all
            actions remain available with normal Tab and Enter.
          </p>
          <div className="row">
            <button type="button" className="btn" onClick={() => setHelpOpen(false)}>
              Close help
            </button>
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
