import { useEffect, useRef, useState, type MouseEvent as ReactMouseEvent } from "react";
import { Lock, Play, TriangleExclamationPoint } from "lucide-react";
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
  formatTimestampWithUtc,
  SCENARIO_OPTIONS,
} from "../lib/format";
import { isRoutePath, PRIMARY_ROUTES, type RoutePath } from "../lib/routes";
import { RlsIsolationBadge } from "./StatusBadge";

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
  const simInFlightRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const canRunSimulator = session !== null && session.capabilities.run_simulator === true;
  const simulatorLockReason =
    session?.lock_reasons.run_simulator ?? "Requires demo simulator permission";
  const simulatorDisabled =
    !api || !session || contextLoading || !canRunSimulator || simInFlight;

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

  const selectedTenant = directory.tenants.find((tenant) => tenant.slug === selectedTenantSlug);
  const activeRoute: RoutePath | null = isRoutePath(route) ? route : null;

  return (
    <>
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <header className="shell-header" role="banner">
        <div className="brand-block">
          <a
            className="brand-wordmark"
            href="/workbench"
            onClick={(event) => handleNav(event, "/workbench")}
          >
            <svg
              className="brand-mark"
              width="26"
              height="26"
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
          <span className="demo-badge">Demo environment</span>
        </div>

        <div className="shell-controls">
          <div className="shell-control-group" role="group" aria-label="Session context">
            <div className="shell-control">
              <label htmlFor="tenant-select">Tenant</label>
              <select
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
                onChange={(event) => onContextChange(selectedTenantSlug, event.target.value as Role)}
              >
                {directory.roles.map((role) => (
                  <option key={role} value={role}>
                    {role}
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
            <button
              type="button"
              className="btn btn-shell-primary"
              onClick={() => void handleRunScenario()}
              disabled={simulatorDisabled}
              aria-label="Run scenario"
              aria-describedby={
                !contextLoading && !canRunSimulator ? "simulator-lock-reason" : undefined
              }
            >
              <Play size={14} aria-hidden="true" />
              {simInFlight ? "Running scenario..." : "Run scenario"}
            </button>
          </div>
        </div>

        <div className="shell-rls">
          <RlsIsolationBadge status={scorecard?.rls_verification.status ?? "NOT_VERIFIED"} />
        </div>

        {contextLoading ? (
          <div className="header-lock-reason" role="status" aria-live="polite">
            <Lock size={14} aria-hidden="true" />
            <span>
              Switching tenant context; mutations locked until the new authorized session resolves.
            </span>
          </div>
        ) : !session ? (
          <div className="header-lock-reason">
            <Lock size={14} aria-hidden="true" />
            <span>Authorized session required before mutations can run.</span>
          </div>
        ) : !canRunSimulator ? (
          <div className="header-lock-reason" id="simulator-lock-reason">
            <Lock size={14} aria-hidden="true" />
            <span>Simulator locked: {simulatorLockReason}</span>
          </div>
        ) : null}
      </header>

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

      {contextLoading || sessionError || session || simError ? (
        <div className="context-strip">
          {contextLoading ? (
            <div className="context-primary">
              <span>
                Authorizing tenant {selectedTenant?.name ?? selectedTenantSlug} as{" "}
                <span className="mono">{selectedRole}</span>...
              </span>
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
          {session && !contextLoading ? (
            <div className="context-summary-row">
              <span role="status" aria-live="polite" className="context-primary break-anywhere">
                <span className="context-item">
                  <span className="context-label">Tenant</span>{" "}
                  <strong>{session.tenant.name}</strong>{" "}
                  <span className="mono context-code">{session.tenant.short_code}</span>
                </span>
                <span className="context-sep" aria-hidden="true">
                  ·
                </span>
                <span className="context-item">
                  <span className="context-label">Role</span>{" "}
                  <span className="mono">{session.actor.role}</span>
                </span>
                <span className="context-sep" aria-hidden="true">
                  ·
                </span>
                <span className="context-item">
                  <span className="context-label">Expires</span>{" "}
                  <span className="tabular">{formatTimestampWithUtc(session.expires_at)}</span>
                </span>
              </span>

              <details className="shell-details">
                <summary className="shell-details-summary">Session &amp; RLS details</summary>
                <div className="shell-details-body">
                  <dl className="shell-details-grid">
                    <dt>Actor</dt>
                    <dd className="mono break-anywhere">{session.actor.sub}</dd>
                    <dt>Session expires</dt>
                    <dd className="tabular">{formatTimestampWithUtc(session.expires_at)}</dd>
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
              </details>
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
                <details className="shell-details">
                  <summary className="shell-details-summary">Run details</summary>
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
