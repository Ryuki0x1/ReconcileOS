import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock,
  Keyboard,
  SlidersHorizontal,
  TriangleExclamationPoint,
} from "lucide-react";
import type { CaseStatus, CaseSummaryResponse } from "../api/types";
import type { CaseQueueState, QueueSort, SlaFilter } from "../hooks/useCaseQueue";
import {
  compareDecimalStrings,
  formatDecimalString,
  formatSignedDecimalString,
  isValidDecimalString,
} from "../lib/decimal";
import {
  ALL_CASE_STATUSES,
  caseStatusTone,
  formatRelativeTime,
  formatSlaExact,
} from "../lib/format";
import { CaseStatusIcon } from "./StatusBadge";
import { NotificationBell } from "./ui/rare/notification-bell";
import "./QueuePanel.css";

interface QueuePanelProps {
  queue: CaseQueueState;
  selectedCaseId: string | null;
  onSelectCase: (caseId: string) => void;
  idPrefix: string;
  shortcutsEnabled: boolean;
  onToggleShortcuts: (enabled: boolean) => void;
  onOpenShortcutsHelp: () => void;
  allowKeyboardShortcuts: boolean;
  inDrawer?: boolean;
}

const CURRENCY_OPTIONS = ["USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CHF"];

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

const SLA_LABELS: Record<SlaFilter, string> = {
  all: "All SLAs",
  overdue: "Overdue",
  due_soon: "Due soon (6h)",
};

const SORT_LABELS: Record<QueueSort, string> = {
  sla_asc: "SLA deadline, nearest",
  variance_desc: "Variance, largest",
  updated_desc: "Recently updated",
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

function readableInjectionStatus(status: CaseSummaryResponse["injection_status"]): string {
  if (status === "QUARANTINED") {
    return "Quarantined email";
  }
  if (status === "SCAN_UNAVAILABLE") {
    return "Email scan unavailable";
  }
  return "Clean";
}

function varianceToneClass(value: string | null): string {
  if (value === null) {
    return "qp-variance qp-variance-missing";
  }
  if (!isValidDecimalString(value)) {
    return "qp-variance";
  }
  const cmp = compareDecimalStrings(value, "0");
  if (cmp < 0) {
    return "qp-variance qp-variance-negative";
  }
  if (cmp === 0) {
    return "qp-variance qp-variance-zero";
  }
  return "qp-variance";
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) {
    return false;
  }
  return Boolean(
    target.closest(
      "input, textarea, select, [contenteditable]:not([contenteditable='false']), [role='menu'], [role='listbox']",
    ),
  );
}

export function QueuePanel({
  queue,
  selectedCaseId,
  onSelectCase,
  idPrefix,
  shortcutsEnabled,
  onToggleShortcuts,
  onOpenShortcutsHelp,
  allowKeyboardShortcuts,
  inDrawer = false,
}: QueuePanelProps) {
  const listRef = useRef<HTMLUListElement | null>(null);
  const rowRefs = useRef<Record<string, HTMLAnchorElement | null>>({});
  const focusedIndexRef = useRef<number | null>(null);
  const focusedCaseIdRef = useRef<string | null>(null);
  const rowFocusActiveRef = useRef<boolean>(false);
  const filterToggleRef = useRef<HTMLButtonElement | null>(null);
  const filtersPanelRef = useRef<HTMLDivElement | null>(null);
  const emptyClearFiltersRef = useRef<HTMLButtonElement | null>(null);
  const [focusedIndex, setFocusedIndex] = useState<number | null>(null);
  const [filtersOpen, setFiltersOpen] = useState(false);

  const { filters, items, data, loading, error, validationError } = queue;

  const activeFilterCount = useMemo(() => {
    let count = filters.statuses.length;
    if (filters.currency !== "") count += 1;
    if (filters.minVariance !== "") count += 1;
    if (filters.maxVariance !== "") count += 1;
    if (filters.slaFilter !== "all") count += 1;
    if (filters.injectionOnly) count += 1;
    if (filters.sort !== "sla_asc") count += 1;
    return count;
  }, [filters]);

  const activeSummaryParts = useMemo(() => {
    const parts: string[] = [];
    if (filters.statuses.length > 0) {
      parts.push(filters.statuses.map(readableCaseStatus).join(", "));
    }
    if (filters.currency) {
      parts.push(filters.currency);
    }
    if (filters.minVariance !== "" || filters.maxVariance !== "") {
      const min = filters.minVariance !== "" ? filters.minVariance : "0";
      const max = filters.maxVariance !== "" ? filters.maxVariance : "any";
      parts.push(`variance ${min}–${max}`);
    }
    if (filters.slaFilter !== "all") {
      parts.push(SLA_LABELS[filters.slaFilter]);
    }
    if (filters.injectionOnly) {
      parts.push("injection flagged");
    }
    if (filters.sort !== "sla_asc") {
      parts.push(`sorted: ${SORT_LABELS[filters.sort].toLowerCase()}`);
    }
    return parts;
  }, [filters]);

  // Track whether focus is currently on a queue row so refresh/filter focus
  // restoration never steals focus from shell, ledger, inputs, or drawer controls.
  useEffect(() => {
    const handleFocusIn = (event: FocusEvent) => {
      const target = event.target;
      const list = listRef.current;
      if (
        list &&
        target instanceof Element &&
        list.contains(target) &&
        target.closest("a[data-case-id]")
      ) {
        rowFocusActiveRef.current = true;
        return;
      }
      rowFocusActiveRef.current = false;
    };
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target;
      const list = listRef.current;
      if (!list || !(target instanceof Node) || !list.contains(target)) {
        rowFocusActiveRef.current = false;
      }
    };
    document.addEventListener("focusin", handleFocusIn, true);
    document.addEventListener("pointerdown", handlePointerDown, true);
    return () => {
      document.removeEventListener("focusin", handleFocusIn, true);
      document.removeEventListener("pointerdown", handlePointerDown, true);
    };
  }, []);

  // Keep j/k focus tracking bounded when filtering or refreshing shrinks/reorders items,
  // and restore focus only when the previously focused row actually disappears while focused.
  useEffect(() => {
    if ((loading && !data) || validationError) {
      return;
    }
    const active = document.activeElement;
    const focusLost =
      !active ||
      active === document.body ||
      active === document.documentElement ||
      !document.contains(active);

    if (items.length === 0) {
      const hadActiveRowFocus = rowFocusActiveRef.current && focusedCaseIdRef.current !== null;
      focusedIndexRef.current = null;
      focusedCaseIdRef.current = null;
      rowFocusActiveRef.current = false;
      setFocusedIndex(null);
      if (hadActiveRowFocus && focusLost) {
        const candidates = [emptyClearFiltersRef.current, filterToggleRef.current];
        const fallback = candidates.find(
          (node): node is HTMLButtonElement =>
            node !== null && !node.disabled && node.getClientRects().length > 0,
        );
        fallback?.focus();
      }
      return;
    }
    const previousCaseId = focusedCaseIdRef.current;
    const previousIndex = focusedIndexRef.current;
    if (previousCaseId) {
      const matchingIndex = items.findIndex((item) => item.id === previousCaseId);
      if (matchingIndex >= 0) {
        if (matchingIndex !== previousIndex) {
          focusedIndexRef.current = matchingIndex;
          setFocusedIndex(matchingIndex);
        }
        return;
      }
    }
    if (previousIndex !== null) {
      const clamped = Math.min(items.length - 1, Math.max(0, previousIndex));
      const targetItem = items[clamped];
      focusedIndexRef.current = clamped;
      focusedCaseIdRef.current = targetItem.id;
      if (clamped !== previousIndex) {
        setFocusedIndex(clamped);
      }
      if (rowFocusActiveRef.current && focusLost) {
        rowRefs.current[targetItem.id]?.focus();
      }
    }
  }, [items, data, loading, validationError]);

  const handleListKeyDown = (event: ReactKeyboardEvent<HTMLUListElement>) => {
    if (
      !allowKeyboardShortcuts ||
      event.defaultPrevented ||
      event.ctrlKey ||
      event.metaKey ||
      event.altKey ||
      event.shiftKey ||
      event.nativeEvent.isComposing
    ) {
      return;
    }
    if (document.querySelector('[role="dialog"][aria-modal="true"]')) {
      return;
    }
    if (isEditableTarget(event.target)) {
      return;
    }
    const rowLink =
      event.target instanceof Element ? event.target.closest("a[data-case-id]") : null;
    if (
      !(rowLink instanceof HTMLAnchorElement) ||
      !listRef.current?.contains(rowLink) ||
      document.activeElement !== rowLink
    ) {
      return;
    }
    if (event.key === "j" || event.key === "k") {
      if (items.length === 0) {
        return;
      }
      event.preventDefault();
      const maxIndex = items.length - 1;
      const currentCaseId = rowLink.getAttribute("data-case-id");
      const matchedIndex = currentCaseId
        ? items.findIndex((item) => item.id === currentCaseId)
        : -1;
      const rawPrevious = matchedIndex >= 0 ? matchedIndex : focusedIndexRef.current;
      const previous =
        rawPrevious === null ? 0 : Math.min(maxIndex, Math.max(0, rawPrevious));
      const nextIndex =
        event.key === "j"
          ? Math.min(maxIndex, previous + 1)
          : Math.max(0, previous - 1);
      const nextItem = items[nextIndex];
      focusedIndexRef.current = nextIndex;
      focusedCaseIdRef.current = nextItem ? nextItem.id : null;
      rowFocusActiveRef.current = Boolean(nextItem);
      setFocusedIndex(nextIndex);
      if (nextItem) {
        rowRefs.current[nextItem.id]?.focus();
      }
    }
  };

  // Capture Escape before document-level modal listeners so closing expanded
  // filters (from either the trigger or inside the panel) inside the mobile
  // queue drawer does not dismiss the drawer itself.
  useEffect(() => {
    if (!filtersOpen) {
      return;
    }
    const handleEscapeCapture = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.isComposing || event.defaultPrevented) {
        return;
      }
      const toggle = filterToggleRef.current;
      const panel = filtersPanelRef.current;
      const target = event.target;
      const inToggle = Boolean(toggle && target instanceof Node && toggle.contains(target));
      const inPanel = Boolean(panel && target instanceof Node && panel.contains(target));
      if (inToggle || inPanel) {
        event.preventDefault();
        event.stopPropagation();
        event.stopImmediatePropagation();
        setFiltersOpen(false);
        toggle?.focus();
      }
    };
    window.addEventListener("keydown", handleEscapeCapture, true);
    return () => window.removeEventListener("keydown", handleEscapeCapture, true);
  }, [filtersOpen]);

  const total = data?.total ?? 0;
  const page = data?.page ?? filters.page;
  const pageSize = data?.page_size ?? filters.pageSize;
  const startIndex = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const endIndex = Math.min(page * pageSize, total);

  const announcement = loading
    ? data
      ? `Refreshing exception queue; showing ${items.length} of ${total} cases`
      : "Loading exception queue"
    : error
      ? "Exception queue failed to load"
      : validationError
        ? `Filter validation: ${validationError}`
        : data
          ? `Showing ${items.length} of ${total} cases, page ${page}`
          : "";

  const filtersPanelId = `${idPrefix}-filters-panel`;
  const needsReviewFilterActive =
    filters.statuses.length === 1 && filters.statuses[0] === "HITL_PAUSED";
  const needsReviewOnPage = items.filter((item) => item.status === "HITL_PAUSED").length;
  const hasLoadedReviewData = data !== null && !error && !validationError;
  const needsReviewCountComplete =
    data !== null && items.length === data.total && !error && !validationError;
  const needsReviewCount = needsReviewFilterActive ? items.length : needsReviewOnPage;
  const reviewBellCount = !hasLoadedReviewData
    ? 0
    : needsReviewCountComplete
      ? needsReviewCount
      : needsReviewOnPage > 0
        ? 1
        : 0;
  const reviewBellLabel = needsReviewFilterActive
    ? "Show all case statuses"
    : "Filter queue to cases needing review";

  return (
    <section
      className={`queue-panel qp-panel${inDrawer ? " queue-panel-drawer" : ""}`}
      aria-label="Exception queue"
    >
      <div className="queue-header qp-header">
        <div className="qp-header-row">
          <div className="qp-header-copy">
            <div className="qp-title-row">
              <h2 className="qp-title">Exception queue</h2>
              {data ? (
                <span className="small muted tabular qp-count">
                  {items.length} of {total}
                </span>
              ) : null}
            </div>
            {data ? (
              <p className="qp-tenant">
                {data.tenant.name} ({data.tenant_short_code})
              </p>
            ) : null}
          </div>
          {!inDrawer ? (
            <NotificationBell
              className="qp-review-bell"
              count={reviewBellCount}
              variant={needsReviewCountComplete ? "count" : "dot"}
              size={40}
              color="orange"
              aria-label={reviewBellLabel}
              aria-pressed={needsReviewFilterActive}
              title={reviewBellLabel}
              statusText={
                needsReviewFilterActive
                  ? "Needs review filter on"
                  : needsReviewCountComplete && needsReviewCount > 0
                    ? `${needsReviewCount} case${needsReviewCount === 1 ? "" : "s"} needing review`
                    : ""
              }
              onClick={() =>
                queue.updateFilters({
                  statuses: needsReviewFilterActive ? [] : ["HITL_PAUSED"],
                })
              }
            />
          ) : null}
        </div>
        <p className="visually-hidden" role="status" aria-live="polite">
          {announcement}
        </p>
      </div>

      <form
        className="queue-filter-form"
        aria-label="Exception queue filters"
        onSubmit={(event) => event.preventDefault()}
      >
        <div className="qp-filter-bar">
          <button
            ref={filterToggleRef}
            type="button"
            className="qp-filter-toggle"
            aria-expanded={filtersOpen}
            aria-controls={filtersPanelId}
            onClick={() => setFiltersOpen((open) => !open)}
          >
            <SlidersHorizontal size={14} aria-hidden="true" />
            <span>Filters</span>
            {activeFilterCount > 0 ? (
              <span className="qp-filter-count" aria-label={`${activeFilterCount} active`}>
                {activeFilterCount}
              </span>
            ) : null}
            {filtersOpen ? (
              <ChevronUp size={14} aria-hidden="true" />
            ) : (
              <ChevronDown size={14} aria-hidden="true" />
            )}
          </button>

          <button
            type="button"
            className="btn btn-quiet btn-small qp-clear-btn"
            onClick={queue.clearFilters}
            disabled={!queue.hasActiveFilters}
          >
            Clear filters
          </button>
        </div>

        {!filtersOpen && activeSummaryParts.length > 0 ? (
          <p className="qp-active-summary">Active: {activeSummaryParts.join(" · ")}</p>
        ) : null}

        <div
          ref={filtersPanelRef}
          id={filtersPanelId}
          className="qp-filters-panel"
          hidden={!filtersOpen}
        >
          <fieldset className="fieldset-reset">
            <legend className="field-label">Status</legend>
            <div className="qp-status-list">
              {ALL_CASE_STATUSES.map((status: CaseStatus) => {
                const inputId = `${idPrefix}-status-${status}`;
                return (
                  <label
                    key={status}
                    className="qp-status-row"
                    htmlFor={inputId}
                    title={status}
                  >
                    <input
                      id={inputId}
                      type="checkbox"
                      checked={filters.statuses.includes(status)}
                      onChange={(event) => queue.setStatus(status, event.target.checked)}
                    />
                    <span>{readableCaseStatus(status)}</span>
                  </label>
                );
              })}
            </div>
          </fieldset>

          <div className="queue-filter-grid">
            <div className="queue-filter-span">
              <label className="field-label" htmlFor={`${idPrefix}-currency`}>
                Currency
              </label>
              <select
                id={`${idPrefix}-currency`}
                className="field-input"
                value={filters.currency}
                onChange={(event) => queue.updateFilters({ currency: event.target.value })}
              >
                <option value="">Any currency</option>
                {CURRENCY_OPTIONS.map((currency) => (
                  <option key={currency} value={currency}>
                    {currency}
                  </option>
                ))}
              </select>
              <p className="field-hint">Required for variance filters and variance sort.</p>
            </div>

            <div>
              <label className="field-label" htmlFor={`${idPrefix}-min-variance`}>
                Min variance
              </label>
              <input
                id={`${idPrefix}-min-variance`}
                className="field-input field-input-mono"
                type="text"
                inputMode="decimal"
                autoComplete="off"
                placeholder="0.00"
                value={filters.minVariance}
                aria-invalid={validationError ? "true" : undefined}
                aria-describedby={validationError ? `${idPrefix}-filter-error` : undefined}
                onChange={(event) => queue.updateFilters({ minVariance: event.target.value })}
              />
            </div>

            <div>
              <label className="field-label" htmlFor={`${idPrefix}-max-variance`}>
                Max variance
              </label>
              <input
                id={`${idPrefix}-max-variance`}
                className="field-input field-input-mono"
                type="text"
                inputMode="decimal"
                autoComplete="off"
                placeholder="0.00"
                value={filters.maxVariance}
                aria-invalid={validationError ? "true" : undefined}
                aria-describedby={validationError ? `${idPrefix}-filter-error` : undefined}
                onChange={(event) => queue.updateFilters({ maxVariance: event.target.value })}
              />
            </div>

            <div className="queue-filter-span">
              <label className="field-label" htmlFor={`${idPrefix}-sla-filter`}>
                SLA
              </label>
              <select
                id={`${idPrefix}-sla-filter`}
                className="field-input"
                value={filters.slaFilter}
                onChange={(event) =>
                  queue.updateFilters({ slaFilter: event.target.value as SlaFilter })
                }
              >
                <option value="all">All SLAs</option>
                <option value="overdue">Overdue</option>
                <option value="due_soon">Due soon (6h)</option>
              </select>
            </div>

            <div className="queue-filter-span">
              <label className="field-label" htmlFor={`${idPrefix}-sort`}>
                Sort
              </label>
              <select
                id={`${idPrefix}-sort`}
                className="field-input"
                value={filters.sort}
                onChange={(event) =>
                  queue.updateFilters({ sort: event.target.value as QueueSort })
                }
              >
                <option value="sla_asc">SLA deadline, nearest</option>
                <option value="variance_desc">Variance, largest</option>
                <option value="updated_desc">Recently updated</option>
              </select>
            </div>

            <div className="queue-filter-span">
              <label className="qp-status-row" htmlFor={`${idPrefix}-injection`}>
                <input
                  id={`${idPrefix}-injection`}
                  type="checkbox"
                  checked={filters.injectionOnly}
                  onChange={(event) =>
                    queue.updateFilters({ injectionOnly: event.target.checked })
                  }
                />
                <span>Injection flagged only (quarantined or scan unavailable)</span>
              </label>
            </div>
          </div>
        </div>

        {validationError ? (
          <div className="banner banner-review" id={`${idPrefix}-filter-error`} role="alert">
            <TriangleExclamationPoint size={16} aria-hidden="true" />
            <div className="banner-body">
              <span>{validationError}</span>
            </div>
          </div>
        ) : null}
      </form>

      {error ? (
        <div className="banner banner-blocked" role="alert">
          <TriangleExclamationPoint size={16} aria-hidden="true" />
          <div className="banner-body">
            <strong>Queue unavailable</strong>
            <span className="break-anywhere">{error}</span>
            <div>
              <button type="button" className="btn btn-secondary btn-small" onClick={queue.reload}>
                Retry queue
              </button>
            </div>
          </div>
        </div>
      ) : null}

      {loading && data ? (
        <p className="qp-refresh-indicator" aria-hidden="true">
          Refreshing exception queue...
        </p>
      ) : null}

      {loading && !data ? (
        <div aria-hidden="true">
          <ul className="queue-list">
            {Array.from({ length: 6 }).map((_, index) => (
              <li key={index} className="skeleton-row">
                <div className="skeleton-bar skeleton-bar-mid" />
                <div className="skeleton-bar skeleton-bar-short" />
                <div className="skeleton-bar" />
              </li>
            ))}
          </ul>
        </div>
      ) : validationError ? null : data && items.length === 0 ? (
        <div className="empty-state">
          {queue.hasActiveFilters ? (
            <>
              <h3>No matches for these filters</h3>
              <p className="small muted">
                Adjust the status, variance, SLA or injection filters, or clear them to see all
                tenant cases.
              </p>
              <button
                ref={emptyClearFiltersRef}
                type="button"
                className="btn btn-secondary"
                onClick={queue.clearFilters}
              >
                Clear filters
              </button>
            </>
          ) : (
            <>
              <h3>No exceptions in this tenant yet</h3>
              <p className="small muted">
                Run a demo scenario from the header to create a synthetic case for this tenant.
              </p>
            </>
          )}
        </div>
      ) : data ? (
        <>
          <ul
            className="queue-list"
            ref={listRef}
            aria-label="Exception cases"
            onKeyDown={handleListKeyDown}
          >
            {items.map((item, index) => {
              const selected = selectedCaseId === item.id;
              const focused = focusedIndex === index;
              const reasonLabel = item.pause_reason
                ? readablePauseReason(item.pause_reason)
                : readableCaseStatus(item.status);
              const relativeSla = item.sla_deadline_at
                ? formatRelativeTime(item.sla_deadline_at)
                : "No SLA assigned";
              const isOverdue = Boolean(item.sla_deadline_at && relativeSla.endsWith("overdue"));
              const exactSla = item.sla_deadline_at ? formatSlaExact(item.sla_deadline_at) : null;

              return (
                <li key={item.id} className="queue-row">
                  <a
                    ref={(node) => {
                      if (node) {
                        rowRefs.current[item.id] = node;
                      } else {
                        delete rowRefs.current[item.id];
                      }
                    }}
                    href={`/workbench?case=${encodeURIComponent(item.id)}`}
                    className="qp-row-link"
                    aria-current={selected ? "true" : undefined}
                    data-case-id={item.id}
                    data-focused={focused ? "true" : undefined}
                    onClick={(event) => {
                      event.preventDefault();
                      onSelectCase(item.id);
                    }}
                    onFocus={() => {
                      focusedIndexRef.current = index;
                      focusedCaseIdRef.current = item.id;
                      rowFocusActiveRef.current = true;
                      setFocusedIndex(index);
                    }}
                  >
                    <span className="qp-row-primary">
                      <span className="qp-reason" title={item.pause_reason ?? item.status}>
                        {reasonLabel}
                      </span>
                      <span className={varianceToneClass(item.variance_amount)}>
                        {item.variance_amount === null
                          ? "Unavailable"
                          : `${formatSignedDecimalString(item.variance_amount)} ${item.currency}`}
                      </span>
                    </span>

                    <span className="qp-row-signal">
                      <span
                        className={`qp-sla${isOverdue ? " qp-sla-overdue" : ""}`}
                        title={exactSla ?? undefined}
                      >
                        <Clock size={12} aria-hidden="true" />
                        <span>
                          {relativeSla}
                          {exactSla ? (
                            <span className="visually-hidden"> ({exactSla})</span>
                          ) : null}
                        </span>
                      </span>
                      <span
                        className={`qp-status tone-${caseStatusTone(item.status)}`}
                        title={item.status}
                      >
                        <CaseStatusIcon status={item.status} />
                        <span>{readableCaseStatus(item.status)}</span>
                      </span>
                    </span>

                    <span className="qp-row-identity">
                      <span className="qp-vendor">{item.vendor_name}</span>
                      <span className="qp-total">
                        {formatDecimalString(item.invoice_total)} {item.currency}
                      </span>
                    </span>

                    <span className="qp-row-foot">
                      <span className="qp-invoice">{item.external_invoice_id}</span>
                      {selected ? <span className="qp-selected-label">Selected</span> : null}
                    </span>

                    {item.injection_status !== "CLEAN" ? (
                      <span className="qp-injection" title={item.injection_status}>
                        <TriangleExclamationPoint size={12} aria-hidden="true" />
                        <span>{readableInjectionStatus(item.injection_status)}</span>
                      </span>
                    ) : null}
                  </a>
                </li>
              );
            })}
          </ul>

          <div className="qp-shortcuts-row">
            <label className="checkbox-row" htmlFor={`${idPrefix}-shortcuts-enabled`}>
              <input
                id={`${idPrefix}-shortcuts-enabled`}
                type="checkbox"
                checked={shortcutsEnabled}
                onChange={(event) => onToggleShortcuts(event.target.checked)}
              />
              <span className="small">j/k shortcuts</span>
            </label>
            <button
              type="button"
              className="link-button"
              onClick={onOpenShortcutsHelp}
            >
              <Keyboard size={14} aria-hidden="true" />
              Shortcut help
            </button>
          </div>

          <div className="queue-pagination">
            <span className="small muted tabular">
              {total === 0
                ? "Showing 0 of 0 cases"
                : `Showing ${startIndex}–${endIndex} of ${total} · page ${page}`}
            </span>
            <div className="row">
              <button
                type="button"
                className="btn btn-quiet btn-small"
                onClick={() => queue.setPage(page - 1)}
                disabled={page <= 1 || loading}
                aria-label="Previous page"
              >
                <ChevronLeft size={14} aria-hidden="true" />
                Prev
              </button>
              <button
                type="button"
                className="btn btn-quiet btn-small"
                onClick={() => queue.setPage(page + 1)}
                disabled={endIndex >= total || loading}
                aria-label="Next page"
              >
                Next
                <ChevronRight size={14} aria-hidden="true" />
              </button>
            </div>
          </div>
        </>
      ) : null}
    </section>
  );
}
