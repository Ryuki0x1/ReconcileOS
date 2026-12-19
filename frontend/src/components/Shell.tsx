import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from "react";
import { ChevronDown, ChevronUp, Lock, Play, TriangleExclamationPoint } from "lucide-react";
import type { ApiClient } from "../api/client";
import { ApiError, isRequestAborted } from "../api/client";
import type {
  DemoDirectoryResponse,
  DemoTokenResponse,
  EvalScorecard,
  Role,
  ScenarioId,
  SimulatorRunResponse,
} from "../api/types";
import { createLinkedAbort } from "../lib/abort";
import { createIdempotencyKey } from "../lib/keys";
import {
  apiErrorDetailText,
  evalStatusLabel,
  formatTimestampWithUtc,
  SCENARIO_OPTIONS,
} from "../lib/format";
import { isRoutePath, PRIMARY_ROUTES, type RoutePath } from "../lib/routes";
import { Button } from "./Button";
import { RlsIsolationBadge } from "./StatusBadge";

const COMPACT_SHELL_QUERY = "(max-width: 639px)";

const ROLE_LABELS: Record<Role, string> = {
  analyst: "Analyst",
  finance_approver: "Finance approver",
  tenant_admin: "Tenant admin",
  auditor: "Auditor",
};

function formatRoleLabel(role: Role): string {
  return ROLE_LABELS[role] ?? role.replace(/_/g, " ");
}

function readIsCompactViewport(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false;
  }
  return window.matchMedia(COMPACT_SHELL_QUERY).matches;
}

interface ShellProps {
  directory: DemoDirectoryResponse;
  selectedTenantSlug: string;
  selectedRole: Role;
  session: DemoTokenResponse | null;
  contextLoading: boolean;
  sessionError: string | null;
  scorecard: EvalScorecard | null;
  route: RoutePath | "unknown";
  api: ApiClient | null;
  contextEpoch: number;
  contextSignal: AbortSignal;
  isContextCurrent: (epoch: number, signal?: AbortSignal) => boolean;
  simulatorResult: SimulatorRunResponse | null;
  onContextChange: (tenantSlug: string, role: Role) => void;
  onNavigate: (path: RoutePath) => void;
  onRetrySession: () => void;
  onSimulatorCompleted: (result: SimulatorRunResponse, epoch: number) => void;
  onOpenSimulatorCase: (caseId: string) => void;
}

interface PendingSimIntent {
  scenarioId: ScenarioId;
  key: string;
}

export function Shell({
  directory,
  selectedTenantSlug,
  selectedRole,
  session,
  contextLoading,
  sessionError,
  scorecard,
  route,
  api,
  contextEpoch,
  contextSignal,
  isContextCurrent,
  simulatorResult,
  onContextChange,
  onNavigate,
  onRetrySession,
  onSimulatorCompleted,
  onOpenSimulatorCase,
}: ShellProps) {
  const [scenarioId, setScenarioId] = useState<ScenarioId>(SCENARIO_OPTIONS[0].id);
  const [simInFlight, setSimInFlight] = useState(false);
  const [simError, setSimError] = useState<string | null>(null);
  const [pendingIntent, setPendingIntent] = useState<PendingSimIntent | null>(null);
  const [isCompactViewport, setIsCompactViewport] = useState<boolean>(readIsCompactViewport);
  const [demoControlsOpen, setDemoControlsOpen] = useState(false);
  const [sessionDetailsOpen, setSessionDetailsOpen] = useState(false);
  const simInFlightRef = useRef(false);
  const mountedRef = useRef(true);
  const stickyBarRef = useRef<HTMLDivElement | null>(null);
  const navRowRef = useRef<HTMLDivElement | null>(null);
  const controlsToggleRef = useRef<HTMLButtonElement | null>(null);
  const controlsPanelRef = useRef<HTMLDivElement | null>(null);
  const tenantSelectRef = useRef<HTMLSelectElement | null>(null);
  const sessionSummaryRef = useRef<HTMLButtonElement | null>(null);
  const sessionDetailsPanelRef = useRef<HTMLDivElement | null>(null);
  const runDetailsRef = useRef<HTMLDetailsElement | null>(null);
  const runSummaryRef = useRef<HTMLElement | null>(null);
  const prevCompactRef = useRef<boolean>(isCompactViewport);
  const demoControlsOpenRef = useRef<boolean>(demoControlsOpen);
  const pendingFocusRef = useRef<"toggle" | "tenant" | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useLayoutEffect(() => {
    demoControlsOpenRef.current = demoControlsOpen;
  }, [demoControlsOpen]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return;
    }
    const media = window.matchMedia(COMPACT_SHELL_QUERY);
    const syncViewport = () => {
      const nextCompact = media.matches;
      const wasCompact = prevCompactRef.current;
      if (nextCompact !== wasCompact) {
        const active = document.activeElement;
        if (nextCompact && !demoControlsOpenRef.current) {
          if (active && controlsPanelRef.current?.contains(active)) {
            pendingFocusRef.current = "toggle";
          }
        } else if (!nextCompact && active === controlsToggleRef.current) {
          pendingFocusRef.current = "tenant";
        }
        prevCompactRef.current = nextCompact;
        setIsCompactViewport(nextCompact);
      }
    };
    syncViewport();
    if (typeof media.addEventListener === "function") {
      media.addEventListener("change", syncViewport);
      return () => media.removeEventListener("change", syncViewport);
    }
    media.addListener(syncViewport);
    return () => media.removeListener(syncViewport);
  }, []);

  useLayoutEffect(() => {
    const target = pendingFocusRef.current;
    if (!target) {
      return;
    }
    if (target === "toggle" && isCompactViewport) {
      pendingFocusRef.current = null;
      const button = controlsToggleRef.current;
      if (button && !button.hidden) {
        button.focus();
      }
    } else if (target === "tenant" && !isCompactViewport) {
      pendingFocusRef.current = null;
      const panel = controlsPanelRef.current;
      const select = tenantSelectRef.current;
      if (select && panel && !panel.hidden) {
        select.focus();
      }
    }
  }, [isCompactViewport, demoControlsOpen]);

  useEffect(() => {
    const stickyBar = stickyBarRef.current;
    const navRow = navRowRef.current;
    if ((!stickyBar && !navRow) || typeof document === "undefined") {
      return;
    }
    const root = document.documentElement;
    const updateStickyHeight = () => {
      const candidates = [stickyBar, navRow];
      let activeSticky: HTMLElement | null = null;
      for (const el of candidates) {
        if (el && window.getComputedStyle(el).position === "sticky") {
          activeSticky = el;
          break;
        }
      }
      if (!activeSticky) {
        root.style.removeProperty("--shell-sticky-height");
        return;
      }
      const height = Math.ceil(activeSticky.getBoundingClientRect().height);
      if (height > 0) {
        const maxPadding = Math.max(48, Math.floor(window.innerHeight * 0.45));
        root.style.setProperty("--shell-sticky-height", `${Math.min(height + 8, maxPadding)}px`);
      } else {
        root.style.removeProperty("--shell-sticky-height");
      }
    };
    updateStickyHeight();
    const observer =
      typeof ResizeObserver === "function" ? new ResizeObserver(updateStickyHeight) : null;
    if (observer) {
      if (stickyBar) {
        observer.observe(stickyBar);
      }
      if (navRow) {
        observer.observe(navRow);
      }
    }
    window.addEventListener("resize", updateStickyHeight);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", updateStickyHeight);
      root.style.removeProperty("--shell-sticky-height");
    };
  }, []);

  const canRunSimulator = session !== null && session.capabilities.run_simulator === true;
  const simulatorLockReason =
    session?.lock_reasons.run_simulator ?? "Requires demo simulator permission";
  const simulatorDisabled =
    !api || !session || contextLoading || !canRunSimulator || simInFlight;
  const controlsCollapsed = isCompactViewport && !demoControlsOpen;
  const rlsStatus = scorecard?.rls_verification.status ?? "NOT_VERIFIED";

  const handleRunScenario = async () => {
    if (simInFlightRef.current || !api || !session || contextLoading) {
      return;
    }
    if (!canRunSimulator) {
      setSimError(`Simulator locked: ${simulatorLockReason}`);
      return;
    }
    if (pendingIntent && pendingIntent.scenarioId !== scenarioId) {
      setSimError(
        `Previous scenario ${pendingIntent.scenarioId} has an unresolved launch attempt (key ${pendingIntent.key}). Re-select that scenario and retry with the same key to reconcile before launching a different run.`,
      );
      return;
    }
    const key =
      pendingIntent && pendingIntent.scenarioId === scenarioId
        ? pendingIntent.key
        : createIdempotencyKey("sim");
    setPendingIntent({ scenarioId, key });
    setSimError(null);
    simInFlightRef.current = true;
    setSimInFlight(true);
    const epoch = contextEpoch;
    const linked = createLinkedAbort(contextSignal);
    try {
      const result = await api.runSimulator(scenarioId, key, {
        signal: linked.controller.signal,
      });
      if (!mountedRef.current || !isContextCurrent(epoch, linked.controller.signal)) {
        return;
      }
      setPendingIntent(null);
      onSimulatorCompleted(result, epoch);
    } catch (caught: unknown) {
      if (
        !mountedRef.current ||
        isRequestAborted(caught) ||
        !isContextCurrent(epoch, linked.controller.signal)
      ) {
        return;
      }
      if (caught instanceof ApiError) {
        const detailText = apiErrorDetailText(caught.body.detail);
        const suffix = detailText ? ` ${detailText}` : "";
        const correlation = caught.body.correlation_id
          ? ` (correlation ${caught.body.correlation_id})`
          : "";
        if (
          caught.status === 504 ||
          caught.status === 502 ||
          caught.status >= 500 ||
          caught.kind === "timeout" ||
          caught.kind === "network"
        ) {
          setSimError(
            `Outcome unknown for scenario ${scenarioId}. Retry Run scenario with the same scenario to look up/reconcile using existing key ${key} before any new launch. ${caught.body.message}${suffix}${correlation}`,
          );
        } else if (caught.status === 409) {
          setSimError(
            `Launch conflict (${caught.body.error_code}) for existing key ${key}. ${caught.body.message}${suffix}${correlation}`,
          );
        } else if (caught.status === 403 || caught.status === 404 || caught.status === 422) {
          setPendingIntent(null);
          setSimError(
            `Scenario launch rejected (${caught.body.error_code}): ${caught.body.message}${suffix}${correlation}`,
          );
        } else {
          setSimError(
            `Scenario launch failed (${caught.body.error_code}): ${caught.body.message}${suffix}${correlation}`,
          );
        }
      } else {
        setSimError(
          `Outcome unknown for scenario ${scenarioId}. Retry with existing key ${key} before any new launch.`,
        );
      }
    } finally {
      linked.cleanup();
      if (mountedRef.current && isContextCurrent(epoch)) {
        simInFlightRef.current = false;
        setSimInFlight(false);
      }
    }
  };

  const handleNav = (event: ReactMouseEvent<HTMLAnchorElement>, path: RoutePath) => {
    event.preventDefault();
    onNavigate(path);
  };

  const handleControlsKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape" && isCompactViewport && demoControlsOpen) {
      event.preventDefault();
      setDemoControlsOpen(false);
      controlsToggleRef.current?.focus();
    }
  };

  const handleSessionDetailsKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Escape" || !sessionDetailsOpen) {
      return;
    }
    const target = event.target as Node | null;
    const inTrigger = target !== null && sessionSummaryRef.current?.contains(target);
    const inPanel = target !== null && sessionDetailsPanelRef.current?.contains(target);
    if (inTrigger || inPanel) {
      event.preventDefault();
      setSessionDetailsOpen(false);
      sessionSummaryRef.current?.focus();
    }
  };

  const handleRunDetailsKeyDown = (event: ReactKeyboardEvent<HTMLDetailsElement>) => {
    if (event.key === "Escape" && runDetailsRef.current?.open) {
      event.preventDefault();
      runDetailsRef.current.open = false;
      runSummaryRef.current?.focus();
    }
  };

  const selectedTenant = directory.tenants.find((tenant) => tenant.slug === selectedTenantSlug);
  const activeRoute: RoutePath | null = isRoutePath(route) ? route : null;
  const activeTenantName = session ? session.tenant.name : (selectedTenant?.name ?? selectedTenantSlug);
  const activeTenantCode = session ? session.tenant.short_code : (selectedTenant?.short_code ?? null);
  const activeRole = session ? session.actor.role : selectedRole;
  const activeRoleLabel = formatRoleLabel(activeRole);
  const sessionMatchesSelection =
    session !== null &&
    session.tenant.slug === selectedTenantSlug &&
    session.actor.role === selectedRole;
  const showLockReason =
    contextLoading || (!session && !sessionError) || (session !== null && !canRunSimulator);
  const hasContextStrip =
    showLockReason ||
    contextLoading ||
    Boolean(sessionError) ||
    simInFlight ||
    Boolean(pendingIntent && !simError) ||
    Boolean(simulatorResult && session && !contextLoading) ||
    Boolean(simError);

  return (
    <>
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <div ref={stickyBarRef} className="shell-sticky-bar">
      <header className="shell-header" role="banner">
        <div className="shell-top-row">
          <div className="brand-block">
            <a
              className="brand-wordmark"
              href="/workbench"
              onClick={(event) => handleNav(event, "/workbench")}
            >
              <svg
                className="brand-mark"
                width="24"
                height="24"
                viewBox="0 0 80 80"
                aria-hidden="true"
                focusable="false"
              >
                <path
                  d="M6 49Q2 52 6 55L36 70Q40 72 44 70L74 55Q78 52 74 49L40 32Z"
                  fill="#00784A"
                />
                <path
                  d="M6 37Q2 40 6 43L36 58Q40 60 44 58L74 43Q78 40 74 37L40 20Z"
                  fill="#89DFB1"
                />
                <path
                  d="M6 25Q2 28 6 31L36 46Q40 48 44 46L74 31Q78 28 74 25L44 10Q40 8 36 10Z"
                  fill="#FFF3E7"
                  stroke="#D5C6AC"
                />
              </svg>
              <span>
                Reconcile<span className="brand-wordmark-accent">OS</span>
              </span>
            </a>
            <span className="demo-badge">
              Demo<span className="demo-badge-suffix"> environment</span>
            </span>
          </div>

          <button
            ref={controlsToggleRef}
            type="button"
            className="btn btn-shell-secondary btn-small shell-controls-toggle"
            aria-expanded={demoControlsOpen}
            aria-controls="shell-controls-panel"
            hidden={!isCompactViewport}
            onClick={() => setDemoControlsOpen((open) => !open)}
          >
            <span>Demo controls</span>
            {demoControlsOpen ? (
              <ChevronUp size={14} aria-hidden="true" />
            ) : (
              <ChevronDown size={14} aria-hidden="true" />
            )}
          </button>
        </div>

        <div
          ref={controlsPanelRef}
          id="shell-controls-panel"
          className="shell-controls-panel"
          hidden={controlsCollapsed}
          onKeyDown={handleControlsKeyDown}
        >
          <div className="shell-controls">
            <div className="shell-control-group" role="group" aria-label="Session context">
              <div className="shell-control">
                <label htmlFor="tenant-select">Tenant</label>
                <select
                  ref={tenantSelectRef}
                  id="tenant-select"
                  className="field-input"
                  value={selectedTenantSlug}
                  onChange={(event) => onContextChange(event.target.value, selectedRole)}
                >
                  {directory.tenants.map((tenant) => (
                    <option key={tenant.id} value={tenant.slug}>
                      {tenant.name} ({tenant.short_code})
                    </option>
                  ))}
                </select>
              </div>

              <div className="shell-control">
                <label htmlFor="role-select">Role</label>
                <select
                  id="role-select"
                  className="field-input"
                  value={selectedRole}
                  onChange={(event) =>
                    onContextChange(selectedTenantSlug, event.target.value as Role)
                  }
                >
                  {directory.roles.map((role) => (
                    <option key={role} value={role}>
                      {formatRoleLabel(role)}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="shell-simulator" role="group" aria-label="Demo scenario simulator">
              <div className="shell-control">
                <label htmlFor="scenario-select">Scenario</label>
                <select
                  id="scenario-select"
                  className="field-input"
                  value={scenarioId}
                  disabled={simInFlight || contextLoading}
                  onChange={(event) => setScenarioId(event.target.value as ScenarioId)}
                >
                  {SCENARIO_OPTIONS.map((scenario) => (
                    <option key={scenario.id} value={scenario.id}>
                      {scenario.label}
                    </option>
                  ))}
                </select>
              </div>
              <Button
                type="button"
                variant="primary"
                icon={Play}
                busy={simInFlight}
                onClick={() => void handleRunScenario()}
                disabled={simulatorDisabled}
                aria-label="Run scenario"
                aria-describedby={
                  !contextLoading && session && !canRunSimulator
                    ? "simulator-lock-reason"
                    : undefined
                }
              >
                {simInFlight ? "Running scenario..." : "Run scenario"}
              </Button>
            </div>
          </div>

          <div className="shell-rls">
            <RlsIsolationBadge status={rlsStatus} />
          </div>
        </div>
      </header>

      <div ref={navRowRef} className="shell-nav-row" onKeyDown={handleSessionDetailsKeyDown}>
        <div className="shell-nav-main">
          <nav className="primary-nav" aria-label="Primary">
            {PRIMARY_ROUTES.map((item) => (
              <a
                key={item.path}
                href={item.path}
                className="nav-link"
                aria-current={activeRoute === item.path ? "page" : undefined}
                onClick={(event) => handleNav(event, item.path)}
              >
                {item.label}
              </a>
            ))}
          </nav>

          <div className="session-context-bar">
            <span
              className={`session-context-summary break-anywhere${
                sessionMatchesSelection ? " session-context-compact-only" : ""
              }`}
              aria-live="polite"
            >
              <span className="session-context-tenant">
                <strong>{activeTenantName}</strong>
                {activeTenantCode ? (
                  <span className="mono context-code"> ({activeTenantCode})</span>
                ) : null}
              </span>
              <span className="session-context-role">{activeRoleLabel}</span>
            </span>

            {session && !contextLoading ? (
              <button
                ref={sessionSummaryRef}
                type="button"
                className="shell-details-summary"
                aria-expanded={sessionDetailsOpen}
                aria-controls="session-details-panel"
                aria-label="Details: session and RLS"
                onClick={() => setSessionDetailsOpen((open) => !open)}
              >
                <span className="summary-label-desktop">Session &amp; RLS details</span>
                <span className="summary-label-compact">Details</span>
              </button>
            ) : null}
          </div>
        </div>

        {session && !contextLoading ? (
          <div
            ref={sessionDetailsPanelRef}
            id="session-details-panel"
            className="shell-details-panel"
            hidden={!sessionDetailsOpen}
            role="region"
            aria-label="Session and RLS details"
          >
            <dl className="shell-details-grid">
              <dt>Tenant</dt>
              <dd className="break-anywhere">
                {session.tenant.name}{" "}
                <span className="mono context-code">({session.tenant.short_code})</span>
              </dd>
              <dt>Role</dt>
              <dd className="break-anywhere">
                {formatRoleLabel(session.actor.role)}{" "}
                <span className="mono muted">({session.actor.role})</span>
              </dd>
              <dt>Actor</dt>
              <dd className="mono break-anywhere">{session.actor.sub}</dd>
              <dt>Session expires</dt>
              <dd className="tabular">{formatTimestampWithUtc(session.expires_at)}</dd>
              <dt>RLS isolation</dt>
              <dd>{evalStatusLabel(rlsStatus)}</dd>
              {scorecard ? (
                <>
                  <dt>RLS suite</dt>
                  <dd className="mono break-anywhere">
                    {scorecard.rls_verification.suite_revision ?? "not recorded"}
                  </dd>
                  <dt>Tested tenants</dt>
                  <dd className="break-anywhere">
                    {scorecard.rls_verification.tested_tenants.length > 0
                      ? scorecard.rls_verification.tested_tenants.join(", ")
                      : "none"}
                  </dd>
                  <dt>Last RLS run</dt>
                  <dd className="tabular">
                    {scorecard.rls_verification.last_run_at
                      ? formatTimestampWithUtc(scorecard.rls_verification.last_run_at)
                      : "never"}
                  </dd>
                </>
              ) : null}
            </dl>
          </div>
        ) : null}
      </div>
      </div>

      {hasContextStrip ? (
        <div className="context-strip">
          {contextLoading ? (
            <div className="header-lock-reason" role="status" aria-live="polite">
              <Lock size={14} aria-hidden="true" />
              <span>
                Switching tenant context to {selectedTenant?.name ?? selectedTenantSlug} as{" "}
                {formatRoleLabel(selectedRole)}; mutations locked until the authorized session
                resolves.
              </span>
            </div>
          ) : !session && !sessionError ? (
            <div className="header-lock-reason">
              <Lock size={14} aria-hidden="true" />
              <span>Authorized session required before mutations can run.</span>
            </div>
          ) : session && !canRunSimulator ? (
            <div className="header-lock-reason" id="simulator-lock-reason">
              <Lock size={14} aria-hidden="true" />
              <span>Simulator locked: {simulatorLockReason}</span>
            </div>
          ) : null}
          {sessionError && !contextLoading ? (
            <div className="banner banner-blocked stretch" role="alert">
              <TriangleExclamationPoint size={16} aria-hidden="true" />
              <div className="banner-body">
                <strong>Authorized session unavailable</strong>
                <span className="break-anywhere">{sessionError}</span>
                <div>
                  <button type="button" className="btn btn-secondary btn-small" onClick={onRetrySession}>
                    Retry sign-in
                  </button>
                </div>
              </div>
            </div>
          ) : null}
          {simInFlight ? (
            <div className="context-primary" role="status" aria-live="polite">
              <span>
                Launching scenario <span className="mono">{scenarioId}</span>; awaiting server
                response.
              </span>
            </div>
          ) : null}
          {pendingIntent && !simInFlight && !simError ? (
            <div className="banner banner-review stretch" role="status" aria-live="polite">
              <TriangleExclamationPoint size={16} aria-hidden="true" />
              <div className="banner-body">
                <strong>Pending scenario launch</strong>
                <span className="break-anywhere">
                  Scenario <span className="mono">{pendingIntent.scenarioId}</span> has an
                  unresolved launch attempt (key <span className="mono">{pendingIntent.key}</span>).
                  Open Demo controls and retry with the same scenario to reconcile.
                </span>
              </div>
            </div>
          ) : null}
          {simulatorResult && session && !contextLoading ? (
            <div className="context-sim-row">
              <div className="row grow">
                <span className="badge badge-citation">Synthetic demo data</span>
                <span className="break-anywhere" role="status" aria-live="polite">
                  Scenario <span className="mono">{simulatorResult.scenario_id}</span> ·{" "}
                  <span className="mono">{simulatorResult.final_status}</span> · idempotency{" "}
                  <span className="mono">{simulatorResult.idempotency_outcome}</span>
                </span>
              </div>
              <div className="context-sim-actions">
                <details
                  ref={runDetailsRef}
                  className="shell-details run-details"
                  onKeyDown={handleRunDetailsKeyDown}
                >
                  <summary ref={runSummaryRef} className="shell-details-summary">
                    Run details
                  </summary>
                  <div className="shell-details-body">
                    <dl className="shell-details-grid">
                      <dt>Run ID</dt>
                      <dd className="mono break-anywhere">{simulatorResult.run_id}</dd>
                      <dt>ERP retries</dt>
                      <dd className="mono tabular">{simulatorResult.erp_retry_count}</dd>
                      <dt>Audit event</dt>
                      <dd className="mono break-anywhere">{simulatorResult.audit_event_id}</dd>
                    </dl>
                  </div>
                </details>
                <button
                  type="button"
                  className="btn btn-shell-secondary btn-small"
                  onClick={() => onOpenSimulatorCase(simulatorResult.case_id)}
                >
                  Open created case
                </button>
              </div>
            </div>
          ) : null}
          {simError ? (
            <div className="banner banner-blocked stretch" role="alert">
              <TriangleExclamationPoint size={16} aria-hidden="true" />
              <div className="banner-body">
                <strong>Scenario status</strong>
                <span className="break-anywhere">{simError}</span>
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </>
  );
}
