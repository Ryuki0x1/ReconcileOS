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
            ReconcileOS
          </a>
          <span className="demo-badge">Demo environment</span>
        </div>

        <div className="shell-controls">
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

          <div className="shell-simulator">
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
              className="btn"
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
            <span role="status" aria-live="polite">
              Authorizing tenant {selectedTenant?.name ?? selectedTenantSlug} as{" "}
              <span className="mono">{selectedRole}</span>...
            </span>
          ) : null}
          {sessionError && !contextLoading ? (
            <div className="banner banner-blocked grow" role="alert">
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
            <span role="status" aria-live="polite" className="break-anywhere">
              Tenant: <strong>{session.tenant.name}</strong> (
              <span className="mono">{session.tenant.short_code}</span>) · Role:{" "}
              <span className="mono">{session.actor.role}</span> · Actor:{" "}
              <span className="mono">{session.actor.sub}</span> · Session expires{" "}
              {formatTimestampWithUtc(session.expires_at)}
            </span>
          ) : null}
          {session && !contextLoading && scorecard ? (
            <span className="small muted break-anywhere">
              RLS evidence: suite{" "}
              <span className="mono">
                {scorecard.rls_verification.suite_revision ?? "not recorded"}
              </span>{" "}
              · tested tenants{" "}
              {scorecard.rls_verification.tested_tenants.length > 0
                ? scorecard.rls_verification.tested_tenants.join(", ")
                : "none"}{" "}
              · last run{" "}
              {scorecard.rls_verification.last_run_at
                ? formatTimestampWithUtc(scorecard.rls_verification.last_run_at)
                : "never"}
            </span>
          ) : null}
          {simulatorResult && session && !contextLoading ? (
            <div className="row grow">
              <span className="badge badge-citation">Synthetic demo data</span>
              <span className="break-anywhere" role="status" aria-live="polite">
                Scenario run <span className="mono">{simulatorResult.run_id}</span> · scenario{" "}
                <span className="mono">{simulatorResult.scenario_id}</span> · final status{" "}
                <span className="mono">{simulatorResult.final_status}</span> · idempotency{" "}
                <span className="mono">{simulatorResult.idempotency_outcome}</span> · ERP retries{" "}
                <span className="mono tabular">{simulatorResult.erp_retry_count}</span> · audit{" "}
                <span className="mono">{simulatorResult.audit_event_id}</span>
              </span>
              <button
                type="button"
                className="btn btn-secondary btn-small"
                onClick={() => onOpenSimulatorCase(simulatorResult.case_id)}
              >
                Open created case
              </button>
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
