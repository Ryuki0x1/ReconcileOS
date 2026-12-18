import { useEffect, useRef, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Clock,
  Keyboard,
  TriangleExclamationPoint,
} from "lucide-react";
import type { CaseStatus } from "../api/types";
import type { CaseQueueState, QueueSort, SlaFilter } from "../hooks/useCaseQueue";
import { formatDecimalString, formatSignedDecimalString } from "../lib/decimal";
import {
  ALL_CASE_STATUSES,
  caseStatusTone,
  formatRelativeTime,
  formatSlaExact,
} from "../lib/format";
import { CaseStatusIcon } from "./StatusBadge";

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
  const [focusedIndex, setFocusedIndex] = useState<number | null>(null);

  const { filters, items, data, loading, error, validationError } = queue;

  useEffect(() => {
    if (!allowKeyboardShortcuts) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        event.ctrlKey ||
        event.metaKey ||
        event.altKey ||
        event.isComposing
      ) {
        return;
      }
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) {
        return;
      }
      if (isEditableTarget(event.target)) {
        return;
      }
      if (event.key === "j" || event.key === "k") {
        if (items.length === 0) {
          return;
        }
        event.preventDefault();
        const previous = focusedIndexRef.current;
        let nextIndex: number;
        if (event.key === "j") {
          nextIndex = previous === null ? 0 : Math.min(items.length - 1, previous + 1);
        } else {
          nextIndex = previous === null ? 0 : Math.max(0, previous - 1);
        }
        focusedIndexRef.current = nextIndex;
        setFocusedIndex(nextIndex);
        const nextItem = items[nextIndex];
        if (nextItem) {
          rowRefs.current[nextItem.id]?.focus();
        }
        return;
      }
      if (event.key === "Enter") {
        const active = document.activeElement;
        if (active instanceof HTMLElement && listRef.current?.contains(active)) {
          event.preventDefault();
          const caseId = active.getAttribute("data-case-id");
          if (caseId) {
            onSelectCase(caseId);
          }
        }
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [allowKeyboardShortcuts, items, onSelectCase]);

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

  return (
    <section className={`queue-panel${inDrawer ? " queue-panel-drawer" : ""}`} aria-label="Exception queue">
      <div className="queue-header">
        <div className="row-between">
          <h2>Exception queue</h2>
          {data ? (
            <span className="small muted tabular">
              {items.length} of {total}
            </span>
          ) : null}
        </div>
        <p className="visually-hidden" role="status" aria-live="polite">
          {announcement}
        </p>
        {data ? (
          <p className="small muted break-anywhere">
            Tenant: {data.tenant.name} ({data.tenant_short_code})
          </p>
        ) : null}
      </div>

      <form
        className="queue-filter-form"
        aria-label="Exception queue filters"
        onSubmit={(event) => event.preventDefault()}
      >
        <div className="row-between">
          <span className="label">Filters</span>
          <button
            type="button"
            className="btn btn-quiet btn-small"
            onClick={queue.clearFilters}
            disabled={!queue.hasActiveFilters}
          >
            Clear filters
          </button>
        </div>

        <fieldset className="fieldset-reset">
          <legend className="field-label">Status</legend>
          <div className="queue-status-list">
            {ALL_CASE_STATUSES.map((status: CaseStatus) => {
              const inputId = `${idPrefix}-status-${status}`;
              return (
                <label key={status} className="checkbox-row" htmlFor={inputId}>
                  <input
                    id={inputId}
                    type="checkbox"
                    checked={filters.statuses.includes(status)}
                    onChange={(event) => queue.setStatus(status, event.target.checked)}
                  />
                  <span>{status}</span>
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
            <label className="checkbox-row" htmlFor={`${idPrefix}-injection`}>
              <input
                id={`${idPrefix}-injection`}
                type="checkbox"
                checked={filters.injectionOnly}
                onChange={(event) =>
                  queue.updateFilters({ injectionOnly: event.target.checked })
                }
              />
              <span>Injection flagged only (QUARANTINED / SCAN_UNAVAILABLE)</span>
            </label>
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

      <div className="row-between">
        <label className="checkbox-row" htmlFor={`${idPrefix}-shortcuts-enabled`}>
          <input
            id={`${idPrefix}-shortcuts-enabled`}
            type="checkbox"
            checked={shortcutsEnabled}
            onChange={(event) => onToggleShortcuts(event.target.checked)}
          />
          <span className="small">j/k queue shortcuts</span>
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
        <p className="small muted" role="status" aria-live="polite">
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
              <button type="button" className="btn btn-secondary" onClick={queue.clearFilters}>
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
          <ul className="queue-list" ref={listRef} aria-label="Exception cases">
            {items.map((item, index) => {
              const selected = selectedCaseId === item.id;
              const focused = focusedIndex === index;
              return (
                <li key={item.id} className="queue-row">
                  <a
                    ref={(node) => {
                      rowRefs.current[item.id] = node;
                    }}
                    href={`/workbench?case=${encodeURIComponent(item.id)}`}
                    className="queue-row-link"
                    aria-current={selected ? "true" : undefined}
                    data-case-id={item.id}
                    data-focused={focused ? "true" : undefined}
                    onClick={(event) => {
                      event.preventDefault();
                      onSelectCase(item.id);
                    }}
                    onFocus={() => {
                      focusedIndexRef.current = index;
                      setFocusedIndex(index);
                    }}
                  >
                    <span className="queue-row-top">
                      <span className="queue-vendor">{item.vendor_name}</span>
                      <span className="queue-invoice mono">{item.external_invoice_id}</span>
                    </span>
                    <span className="queue-row-mid">
                      <span className={`queue-status tone-${caseStatusTone(item.status)}`}>
                        <CaseStatusIcon status={item.status} />
                        <span>{item.status}</span>
                      </span>
                      <span className="queue-total">
                        {formatDecimalString(item.invoice_total)} {item.currency}
                      </span>
                    </span>
                    <span className="queue-row-bottom">
                      <span className="queue-variance">
                        {item.variance_amount === null
                          ? "Variance: MISSING_EVIDENCE"
                          : `Variance: ${formatSignedDecimalString(item.variance_amount)} ${item.currency}`}
                      </span>
                      {selected ? <span className="queue-selected-label">Selected</span> : null}
                    </span>
                    <span className="queue-meta">
                      <Clock size={12} aria-hidden="true" />
                      <span>
                        {item.sla_deadline_at
                          ? `${formatRelativeTime(item.sla_deadline_at)} · ${formatSlaExact(item.sla_deadline_at)}`
                          : "No SLA assigned"}
                      </span>
                    </span>
                    {item.injection_status !== "CLEAN" ? (
                      <span className="queue-meta tone-blocked">
                        <TriangleExclamationPoint size={12} aria-hidden="true" />
                        <span>Injection: {item.injection_status}</span>
                      </span>
                    ) : null}
                  </a>
                </li>
              );
            })}
          </ul>
          <div className="queue-pagination">
            <span className="small muted tabular">
              {total === 0
                ? "Showing 0 of 0 cases"
                : `Showing ${startIndex}–${endIndex} of ${total} cases · page ${page}`}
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
