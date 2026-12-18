import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ApiClient } from "./api/client";
import {
  ApiError,
  createApiClient,
  fetchDemoDirectory,
  isRequestAborted,
  requestDemoToken,
} from "./api/client";
import type {
  CaseDecisionRequest,
  DemoDirectoryResponse,
  DemoTokenResponse,
  EvalScorecard,
  Role,
  SimulatorRunResponse,
} from "./api/types";
import { Modal } from "./components/Modal";
import { Shell } from "./components/Shell";
import { createLinkedAbort, type LinkedAbort } from "./lib/abort";
import {
  createInFlightIntent,
  decisionIntentKey,
  intentToDecisionPayload,
  isDefinitiveDecisionRejection,
  isValidDecisionReceipt,
  mergeUnresolvedIntentError,
  type DecisionAttemptError,
  type DecisionFeedbackState,
  type SubmitErrorState,
  type UnresolvedDecisionIntent,
} from "./lib/decisionIntent";
import { apiErrorDetailText } from "./lib/format";
import { isRoutePath, type RoutePath } from "./lib/routes";
import { isScorecardGenerationCurrent } from "./lib/scorecardGuard";
import { EvalsView } from "./views/EvalsView";
import { PolicyView } from "./views/PolicyView";
import { WorkbenchView, type OpenCaseRequest } from "./views/WorkbenchView";

type BootState = "loading" | "ready" | "demo_disabled" | "error";

interface PendingGuardAction {
  description: string;
  run: () => void;
}

function routeFromLocation(): RoutePath | "unknown" {
  const normalized = window.location.pathname.replace(/\/+$/, "") || "/";
  if (isRoutePath(normalized)) {
    return normalized;
  }
  if (normalized === "/") {
    return "/workbench";
  }
  return "unknown";
}

function errorText(caught: unknown, fallback: string): string {
  if (caught instanceof ApiError) {
    const detailText = apiErrorDetailText(caught.body.detail);
    return `${caught.body.message}${detailText ? ` ${detailText}` : ""}${
      caught.body.correlation_id ? ` (correlation ${caught.body.correlation_id})` : ""
    }`;
  }
  return fallback;
}

function staleConflictVersionText(detail: unknown): string {
  if (detail && typeof detail === "object") {
    const record = detail as Record<string, unknown>;
    if (
      typeof record.current_checkpoint_version === "number" &&
      typeof record.current_policy_version === "number"
    ) {
      return `Server reports checkpoint v${record.current_checkpoint_version} and policy v${record.current_policy_version}.`;
    }
  }
  return "";
}

function definitiveDecisionError(error: ApiError): SubmitErrorState {
  const { status, body } = error;
  const detailText = apiErrorDetailText(body.detail);
  const correlation = body.correlation_id || "";
  if (status === 403) {
    return {
      kind: "blocked",
      message: "Decision denied by server authorization or policy.",
      detail: [body.message, detailText].filter(Boolean).join(" "),
      code: body.error_code,
      correlationId: correlation || undefined,
    };
  }
  if (status === 409) {
    return {
      kind: "error",
      message: `Decision conflict (${body.error_code}).`,
      detail: [body.message, detailText].filter(Boolean).join(" "),
      code: body.error_code,
      correlationId: correlation || undefined,
    };
  }
  if (status === 422) {
    return {
      kind: "error",
      message: "Decision rejected by server validation.",
      detail: [body.message, detailText].filter(Boolean).join(" "),
      code: body.error_code,
      correlationId: correlation || undefined,
    };
  }
  if (status === 502) {
    return {
      kind: "blocked",
      message: "ERP resolution could not be completed.",
      detail: [body.message, detailText].filter(Boolean).join(" "),
      code: body.error_code,
      correlationId: correlation || undefined,
    };
  }
  return {
    kind: "error",
    message: body.message || `Decision failed with status ${status}.`,
    detail: detailText || undefined,
    code: body.error_code,
    correlationId: correlation || undefined,
  };
}

export default function App() {
  const [bootState, setBootState] = useState<BootState>("loading");
  const [bootError, setBootError] = useState<string | null>(null);
  const [bootNonce, setBootNonce] = useState(0);
  const [directory, setDirectory] = useState<DemoDirectoryResponse | null>(null);

  const [route, setRoute] = useState<RoutePath | "unknown">(() => routeFromLocation());
  const [selectedTenantSlug, setSelectedTenantSlug] = useState("acme-industrial");
  const [selectedRole, setSelectedRole] = useState<Role>("finance_approver");

  const epochRef = useRef(0);
  const [contextEpoch, setContextEpoch] = useState(0);
  const abortRef = useRef<AbortController | null>(null);
  if (abortRef.current === null) {
    abortRef.current = new AbortController();
  }
  const [contextSignal, setContextSignal] = useState<AbortSignal>(abortRef.current.signal);

  const [session, setSession] = useState<DemoTokenResponse | null>(null);
  const [contextLoading, setContextLoading] = useState(false);
  const [sessionError, setSessionError] = useState<string | null>(null);

  const [scorecard, setScorecard] = useState<EvalScorecard | null>(null);
  const [scorecardLoading, setScorecardLoading] = useState(false);
  const [scorecardError, setScorecardError] = useState<string | null>(null);
  const [scorecardNonce, setScorecardNonce] = useState(0);
  const scorecardGenRef = useRef(0);
  const scorecardGetAbortRef = useRef<AbortController | null>(null);

  const [simulatorResult, setSimulatorResult] = useState<SimulatorRunResponse | null>(null);
  const [openCaseRequest, setOpenCaseRequest] = useState<OpenCaseRequest | null>(null);
  const openCaseNonceRef = useRef(0);
  const [unresolvedIntents, setUnresolvedIntents] = useState<
    Record<string, UnresolvedDecisionIntent>
  >({});
  const unresolvedIntentsRef = useRef<Record<string, UnresolvedDecisionIntent>>({});
  const [decisionFeedback, setDecisionFeedback] = useState<
    Record<string, DecisionFeedbackState>
  >({});
  const [caseRefreshNonce, setCaseRefreshNonce] = useState(0);
  const caseRefreshNonceRef = useRef(0);
  const inFlightDecisionKeysRef = useRef<Set<string>>(new Set());

  const policyDirtyRef = useRef(false);
  const [pendingGuard, setPendingGuard] = useState<PendingGuardAction | null>(null);

  const isContextCurrent = useCallback((epoch: number, signal?: AbortSignal): boolean => {
    return epochRef.current === epoch && !(signal?.aborted ?? false);
  }, []);

  const commitUnresolvedIntents = useCallback(
    (next: Record<string, UnresolvedDecisionIntent>) => {
      unresolvedIntentsRef.current = next;
      setUnresolvedIntents(next);
    },
    [],
  );

  const clearUnresolvedIntent = useCallback(
    (key: string) => {
      const current = unresolvedIntentsRef.current[key];
      if (!current || current.status === "in_flight") {
        return;
      }
      const next = { ...unresolvedIntentsRef.current };
      delete next[key];
      commitUnresolvedIntents(next);
    },
    [commitUnresolvedIntents],
  );

  const bumpCaseRefreshNonce = useCallback((): number => {
    const next = caseRefreshNonceRef.current + 1;
    caseRefreshNonceRef.current = next;
    setCaseRefreshNonce(next);
    return next;
  }, []);

  useEffect(() => {
    if (window.location.pathname === "/") {
      window.history.replaceState({}, "", "/workbench");
    }
  }, []);

  const handlePolicyDirtyChange = useCallback((dirty: boolean) => {
    policyDirtyRef.current = dirty;
  }, []);

  const resetContextState = useCallback(
    (epoch: number, controller: AbortController) => {
      epochRef.current = epoch;
      setContextEpoch(epoch);
      setContextSignal(controller.signal);
      setSession(null);
      scorecardGenRef.current += 1;
      scorecardGetAbortRef.current?.abort();
      scorecardGetAbortRef.current = null;
      setScorecard(null);
      setScorecardLoading(false);
      setScorecardError(null);
      setSimulatorResult(null);
      setOpenCaseRequest(null);
      unresolvedIntentsRef.current = {};
      setUnresolvedIntents({});
      setDecisionFeedback({});
      caseRefreshNonceRef.current = 0;
      setCaseRefreshNonce(0);
      inFlightDecisionKeysRef.current.clear();
      setSessionError(null);
      setPendingGuard(null);
      policyDirtyRef.current = false;
    },
    [],
  );

  const beginContext = useCallback(
    (tenantSlug: string, role: Role) => {
      const epoch = epochRef.current + 1;
      epochRef.current = epoch;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      resetContextState(epoch, controller);
      setSelectedTenantSlug(tenantSlug);
      setSelectedRole(role);
      setContextLoading(true);
      if (tenantSlug !== "acme-industrial" && tenantSlug !== "northstar-medtech") {
        setContextLoading(false);
        setSessionError("Unsupported demo tenant selection. Choose a listed demo tenant.");
        return;
      }
      void requestDemoToken({ tenant_slug: tenantSlug, role }, controller.signal)
        .then((response) => {
          if (!isContextCurrent(epoch, controller.signal)) {
            return;
          }
          setSession(response);
          setContextLoading(false);
          setSessionError(null);
        })
        .catch((caught: unknown) => {
          if (!isContextCurrent(epoch, controller.signal) || isRequestAborted(caught)) {
            return;
          }
          setContextLoading(false);
          setSession(null);
          setSessionError(errorText(caught, "Unable to authorize demo session."));
        });
    },
    [isContextCurrent, resetContextState],
  );

  const handleSessionExpired = useCallback((expectedEpoch?: number) => {
    if (expectedEpoch !== undefined && epochRef.current !== expectedEpoch) {
      return;
    }
    const epoch = epochRef.current + 1;
    epochRef.current = epoch;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    resetContextState(epoch, controller);
    setContextLoading(false);
    setSessionError(
      "Session expired. Sensitive tenant records were cleared; request a new demo identity to continue.",
    );
  }, [resetContextState]);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    setBootState("loading");
    setBootError(null);
    fetchDemoDirectory(controller.signal)
      .then((response) => {
        if (!active) {
          return;
        }
        setDirectory(response);
        setBootState("ready");
        const initialTenant =
          response.tenants.find((tenant) => tenant.slug === "acme-industrial") ??
          response.tenants[0];
        const initialRole: Role = response.roles.includes("finance_approver")
          ? "finance_approver"
          : (response.roles[0] ?? "finance_approver");
        if (initialTenant) {
          beginContext(initialTenant.slug, initialRole);
        } else {
          setContextLoading(false);
          setSessionError("No demo tenants are available in the demo directory.");
        }
      })
      .catch((caught: unknown) => {
        if (!active || isRequestAborted(caught)) {
          return;
        }
        if (caught instanceof ApiError && caught.status === 404) {
          setBootState("demo_disabled");
          return;
        }
        setBootState("error");
        setBootError(errorText(caught, "Unable to load the demo directory."));
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [bootNonce, beginContext]);

  const api = useMemo<ApiClient | null>(() => {
    if (!session) {
      return null;
    }
    const sessionEpoch = contextEpoch;
    return createApiClient(session.access_token, () => {
      handleSessionExpired(sessionEpoch);
    });
  }, [session, contextEpoch, handleSessionExpired]);

  useEffect(() => {
    if (!session) {
      return;
    }
    const expiresMs = new Date(session.expires_at).getTime();
    if (Number.isNaN(expiresMs)) {
      return;
    }
    const delay = Math.max(0, expiresMs - Date.now());
    if (delay > 2147483647) {
      return;
    }
    const sessionEpoch = contextEpoch;
    const timer = window.setTimeout(() => {
      handleSessionExpired(sessionEpoch);
    }, delay);
    return () => window.clearTimeout(timer);
  }, [session, contextEpoch, handleSessionExpired]);

  useEffect(() => {
    if (!session || !api || session.capabilities.read_scorecard !== true) {
      setScorecardLoading(false);
      return;
    }
    let active = true;
    const epoch = contextEpoch;
    const gen = ++scorecardGenRef.current;
    const linked = createLinkedAbort(contextSignal);
    scorecardGetAbortRef.current = linked.controller;
    setScorecardLoading(true);
    setScorecardError(null);
    api
      .getEvalScorecard({ signal: linked.controller.signal })
      .then((response) => {
        if (
          !active ||
          !isScorecardGenerationCurrent(
            { epoch, gen },
            {
              epoch: epochRef.current,
              gen: scorecardGenRef.current,
              contextCurrent: isContextCurrent(epoch, linked.controller.signal),
            },
          )
        ) {
          return;
        }
        setScorecard(response);
        setScorecardLoading(false);
      })
      .catch((caught: unknown) => {
        if (
          !active ||
          isRequestAborted(caught) ||
          !isScorecardGenerationCurrent(
            { epoch, gen },
            {
              epoch: epochRef.current,
              gen: scorecardGenRef.current,
              contextCurrent: isContextCurrent(epoch, linked.controller.signal),
            },
          )
        ) {
          return;
        }
        setScorecardLoading(false);
        setScorecardError(errorText(caught, "Unable to load the evaluation scorecard."));
      });
    return () => {
      active = false;
      linked.controller.abort();
      linked.cleanup();
      if (scorecardGetAbortRef.current === linked.controller) {
        scorecardGetAbortRef.current = null;
      }
    };
  }, [api, contextEpoch, contextSignal, isContextCurrent, session, scorecardNonce]);

  const reloadScorecard = useCallback(() => {
    setScorecardNonce((value) => value + 1);
  }, []);

  const beginScorecardRun = useCallback(
    (epoch: number): number | null => {
      if (!isContextCurrent(epoch)) {
        return null;
      }
      scorecardGetAbortRef.current?.abort();
      scorecardGetAbortRef.current = null;
      const runGen = ++scorecardGenRef.current;
      setScorecardError(null);
      setScorecardLoading(false);
      return runGen;
    },
    [isContextCurrent],
  );

  const commitScorecardRun = useCallback(
    (updated: EvalScorecard, epoch: number, runGen: number): void => {
      if (
        !isScorecardGenerationCurrent(
          { epoch, gen: runGen },
          {
            epoch: epochRef.current,
            gen: scorecardGenRef.current,
            contextCurrent: isContextCurrent(epoch),
          },
        )
      ) {
        return;
      }
      setScorecard(updated);
      setScorecardError(null);
      setScorecardLoading(false);
    },
    [isContextCurrent],
  );

  const isScorecardRunCurrent = useCallback(
    (epoch: number, runGen: number): boolean =>
      isScorecardGenerationCurrent(
        { epoch, gen: runGen },
        {
          epoch: epochRef.current,
          gen: scorecardGenRef.current,
          contextCurrent: isContextCurrent(epoch),
        },
      ),
    [isContextCurrent],
  );

  const executeDecisionSubmission = useCallback(
    (
      lookupKey: string,
      idempotencyKey: string,
      expectedTenantId: string,
      caseId: string,
      payload: CaseDecisionRequest,
      epoch: number,
      linked: LinkedAbort,
      submissionApi: ApiClient,
    ) => {
      const markAmbiguous = (attemptError: DecisionAttemptError): void => {
        const refreshToken = bumpCaseRefreshNonce();
        const existing =
          unresolvedIntentsRef.current[lookupKey] ??
          createInFlightIntent(payload, idempotencyKey, attemptError.at);
        const merged = mergeUnresolvedIntentError(existing, attemptError);
        commitUnresolvedIntents({
          ...unresolvedIntentsRef.current,
          [lookupKey]: { ...merged, minReconcileRefreshToken: refreshToken },
        });
      };

      submissionApi
        .submitDecision(caseId, payload, idempotencyKey, { signal: linked.controller.signal })
        .then((response) => {
          if (!isContextCurrent(epoch, linked.controller.signal)) {
            return;
          }
          if (
            !isValidDecisionReceipt(response, {
              caseId,
              idempotencyKey,
              tenantId: expectedTenantId,
            })
          ) {
            markAmbiguous({
              errorCode: "INVALID_RECEIPT",
              errorMessage:
                "Server returned a decision receipt that does not match the reserved request.",
              errorDetail: null,
              correlationId: null,
              at: new Date().toISOString(),
            });
            return;
          }
          const nextIntents = { ...unresolvedIntentsRef.current };
          delete nextIntents[lookupKey];
          commitUnresolvedIntents(nextIntents);
          setDecisionFeedback((previous) => ({
            ...previous,
            [lookupKey]: { receipt: response, submitError: null },
          }));
          bumpCaseRefreshNonce();
        })
        .catch((caught: unknown) => {
          if (!isContextCurrent(epoch, linked.controller.signal) || isRequestAborted(caught)) {
            return;
          }
          const now = new Date().toISOString();
          if (caught instanceof ApiError && isDefinitiveDecisionRejection(caught)) {
            const nextIntents = { ...unresolvedIntentsRef.current };
            delete nextIntents[lookupKey];
            commitUnresolvedIntents(nextIntents);
            const submitError = definitiveDecisionError(caught);
            setDecisionFeedback((previous) => ({
              ...previous,
              [lookupKey]: { receipt: null, submitError },
            }));
            if (caught.status === 403 || caught.status === 409 || caught.status === 502) {
              bumpCaseRefreshNonce();
            }
            return;
          }
          if (caught instanceof ApiError) {
            const detailText = apiErrorDetailText(caught.body.detail).trim();
            const fallbackCode =
              caught.kind === "timeout"
                ? "CLIENT_TIMEOUT"
                : caught.kind === "network"
                  ? "NETWORK_ERROR"
                  : `HTTP_${caught.status}`;
            const versionText =
              caught.body.error_code === "STALE_CASE_CONFLICT"
                ? staleConflictVersionText(caught.body.detail)
                : "";
            const combinedDetail = [detailText, versionText].filter(Boolean).join(" ");
            markAmbiguous({
              errorCode: caught.body.error_code || fallbackCode,
              errorMessage:
                caught.body.message ||
                (caught.kind === "timeout"
                  ? "Decision request timed out; outcome is unknown."
                  : caught.kind === "network"
                    ? "Decision request failed on the network; outcome is unknown."
                    : `Decision submission outcome is unknown (HTTP ${caught.status}).`),
              errorDetail: combinedDetail === "" ? null : combinedDetail,
              correlationId: caught.body.correlation_id || null,
              at: now,
            });
            return;
          }
          markAmbiguous({
            errorCode: "UNEXPECTED_ERROR",
            errorMessage:
              caught instanceof Error && caught.message !== ""
                ? caught.message
                : "Decision submission failed unexpectedly.",
            errorDetail: null,
            correlationId: null,
            at: now,
          });
        })
        .finally(() => {
          linked.cleanup();
          if (isContextCurrent(epoch, linked.controller.signal)) {
            inFlightDecisionKeysRef.current.delete(lookupKey);
          }
        });
    },
    [bumpCaseRefreshNonce, commitUnresolvedIntents, isContextCurrent],
  );

  const submitDecision = useCallback(
    (caseId: string, payload: CaseDecisionRequest, idempotencyKey: string) => {
      if (!session || !api) {
        return;
      }
      const lookupKey = decisionIntentKey(session.tenant.id, session.actor.sub, caseId);
      if (inFlightDecisionKeysRef.current.has(lookupKey)) {
        return;
      }
      if (unresolvedIntentsRef.current[lookupKey]) {
        return;
      }
      const epoch = contextEpoch;
      if (!isContextCurrent(epoch)) {
        return;
      }
      const now = new Date().toISOString();
      inFlightDecisionKeysRef.current.add(lookupKey);
      commitUnresolvedIntents({
        ...unresolvedIntentsRef.current,
        [lookupKey]: createInFlightIntent(payload, idempotencyKey, now),
      });
      setDecisionFeedback((previous) => ({
        ...previous,
        [lookupKey]: { receipt: previous[lookupKey]?.receipt ?? null, submitError: null },
      }));
      const linked = createLinkedAbort(contextSignal);
      executeDecisionSubmission(
        lookupKey,
        idempotencyKey,
        session.tenant.id,
        caseId,
        payload,
        epoch,
        linked,
        api,
      );
    },
    [
      api,
      commitUnresolvedIntents,
      contextEpoch,
      contextSignal,
      executeDecisionSubmission,
      isContextCurrent,
      session,
    ],
  );

  const retryDecision = useCallback(
    (caseId: string) => {
      if (!session || !api) {
        return;
      }
      const lookupKey = decisionIntentKey(session.tenant.id, session.actor.sub, caseId);
      if (inFlightDecisionKeysRef.current.has(lookupKey)) {
        return;
      }
      const existing = unresolvedIntentsRef.current[lookupKey];
      if (!existing || existing.status !== "ambiguous") {
        return;
      }
      const epoch = contextEpoch;
      if (!isContextCurrent(epoch)) {
        return;
      }
      const payload = intentToDecisionPayload(existing);
      inFlightDecisionKeysRef.current.add(lookupKey);
      commitUnresolvedIntents({
        ...unresolvedIntentsRef.current,
        [lookupKey]: { ...existing, status: "in_flight" },
      });
      setDecisionFeedback((previous) => ({
        ...previous,
        [lookupKey]: { receipt: previous[lookupKey]?.receipt ?? null, submitError: null },
      }));
      const linked = createLinkedAbort(contextSignal);
      executeDecisionSubmission(
        lookupKey,
        existing.idempotencyKey,
        session.tenant.id,
        caseId,
        payload,
        epoch,
        linked,
        api,
      );
    },
    [
      api,
      commitUnresolvedIntents,
      contextEpoch,
      contextSignal,
      executeDecisionSubmission,
      isContextCurrent,
      session,
    ],
  );

  const clearDecisionError = useCallback(
    (caseId: string) => {
      if (!session) {
        return;
      }
      const key = decisionIntentKey(session.tenant.id, session.actor.sub, caseId);
      setDecisionFeedback((previous) => {
        const entry = previous[key];
        if (!entry || entry.submitError === null) {
          return previous;
        }
        return { ...previous, [key]: { ...entry, submitError: null } };
      });
    },
    [session],
  );

  const runGuarded = useCallback((action: () => void, description: string) => {
    if (policyDirtyRef.current) {
      setPendingGuard({ description, run: action });
      return;
    }
    action();
  }, []);

  const applyRoute = useCallback((path: RoutePath) => {
    if (window.location.pathname !== path) {
      window.history.pushState({}, "", path);
    }
    setRoute(path);
  }, []);

  const handleNavigate = useCallback(
    (path: RoutePath) => {
      if (route === path) {
        return;
      }
      runGuarded(
        () => applyRoute(path),
        "Leaving Tenant policy will discard unsaved policy changes.",
      );
    },
    [applyRoute, route, runGuarded],
  );

  const handleContextChange = useCallback(
    (tenantSlug: string, role: Role) => {
      if (tenantSlug === selectedTenantSlug && role === selectedRole) {
        return;
      }
      runGuarded(
        () => beginContext(tenantSlug, role),
        "Switching tenant or role discards unsaved policy changes and clears all current tenant records, selections and drafts.",
      );
    },
    [beginContext, runGuarded, selectedRole, selectedTenantSlug],
  );

  useEffect(() => {
    const handlePopState = () => {
      const nextRoute = routeFromLocation();
      if (nextRoute === route) {
        return;
      }
      if (policyDirtyRef.current) {
        const restorePath = route === "unknown" ? "/workbench" : route;
        window.history.pushState({}, "", restorePath);
        setPendingGuard({
          description: "Leaving Tenant policy will discard unsaved policy changes.",
          run: () => {
            const target = nextRoute === "unknown" ? "/workbench" : nextRoute;
            applyRoute(target);
          },
        });
        return;
      }
      setRoute(nextRoute);
    };
    window.addEventListener("popstate", handlePopState);
    return () => window.removeEventListener("popstate", handlePopState);
  }, [applyRoute, route]);

  const handleScenarioCompleted = useCallback(
    (result: SimulatorRunResponse, epoch: number) => {
      if (!isContextCurrent(epoch)) {
        return;
      }
      setSimulatorResult(result);
      if (route === "/workbench") {
        openCaseNonceRef.current += 1;
        setOpenCaseRequest({ caseId: result.case_id, nonce: openCaseNonceRef.current });
      }
    },
    [isContextCurrent, route],
  );

  const handleOpenSimulatorCase = useCallback(
    (caseId: string) => {
      const action = () => {
        openCaseNonceRef.current += 1;
        setOpenCaseRequest({ caseId, nonce: openCaseNonceRef.current });
        applyRoute("/workbench");
      };
      runGuarded(
        action,
        "Opening the created case leaves Tenant policy and discards unsaved policy changes.",
      );
    },
    [applyRoute, runGuarded],
  );

  const handleRetrySession = useCallback(() => {
    beginContext(selectedTenantSlug, selectedRole);
  }, [beginContext, selectedRole, selectedTenantSlug]);

  if (bootState === "loading") {
    return (
      <div className="app-shell">
        <main id="main-content" className="app-main" tabIndex={-1}>
          <div className="boot-notice" role="status" aria-live="polite">
            <span className="brand-wordmark">ReconcileOS</span>
            <h1>Loading demo environment</h1>
            <p className="muted">
              Checking the demo tenant directory before loading any tenant data...
            </p>
            <div className="skeleton-inline" aria-hidden="true">
              <div className="skeleton-line" style={{ width: "60%" }} />
              <div className="skeleton-line" style={{ width: "80%" }} />
            </div>
          </div>
        </main>
      </div>
    );
  }

  if (bootState === "demo_disabled") {
    return (
      <div className="app-shell">
        <main id="main-content" className="app-main" tabIndex={-1}>
          <div className="boot-notice" role="alert">
            <span className="brand-wordmark">ReconcileOS</span>
            <h1>Demo environment unavailable (DEMO_MODE=false)</h1>
            <p>
              The ReconcileOS API returned HTTP 404 for{" "}
              <span className="mono">/api/v1/auth/demo-directory</span>. Demo tenant switching,
              demo token issuance, scenario simulation and manual eval runs are disabled on this
              server.
            </p>
            <p className="muted">
              No tenant records were loaded. Use your organization&apos;s configured identity
              provider or authorized API session to access tenant data, or enable demo mode on a
              local deployment.
            </p>
            <div>
              <button
                type="button"
                className="btn"
                onClick={() => setBootNonce((value) => value + 1)}
              >
                Recheck demo availability
              </button>
            </div>
          </div>
        </main>
      </div>
    );
  }

  if (bootState === "error" || !directory) {
    return (
      <div className="app-shell">
        <main id="main-content" className="app-main" tabIndex={-1}>
          <div className="boot-notice" role="alert">
            <span className="brand-wordmark">ReconcileOS</span>
            <h1>Demo directory unavailable</h1>
            <p>{bootError ?? "Unable to load the demo directory."}</p>
            <p className="muted">
              No tenant records were loaded. Confirm the backend API is reachable and retry.
            </p>
            <div>
              <button
                type="button"
                className="btn"
                onClick={() => setBootNonce((value) => value + 1)}
              >
                Retry context load
              </button>
            </div>
          </div>
        </main>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <Shell
        key={contextEpoch}
        directory={directory}
        selectedTenantSlug={selectedTenantSlug}
        selectedRole={selectedRole}
        session={session}
        contextLoading={contextLoading}
        sessionError={sessionError}
        scorecard={scorecard}
        route={route}
        api={api}
        contextEpoch={contextEpoch}
        contextSignal={contextSignal}
        isContextCurrent={isContextCurrent}
        simulatorResult={simulatorResult}
        onContextChange={handleContextChange}
        onNavigate={handleNavigate}
        onRetrySession={handleRetrySession}
        onSimulatorCompleted={handleScenarioCompleted}
        onOpenSimulatorCase={handleOpenSimulatorCase}
      />

      <main id="main-content" className="app-main" tabIndex={-1}>
        {route === "unknown" ? (
          <div className="boot-notice">
            <h1>Page not found</h1>
            <p className="muted">
              This route is not part of the ReconcileOS workbench. Choose Workbench, Tenant policy
              or Eval &amp; guardrails from the navigation.
            </p>
            <div>
              <a
                href="/workbench"
                className="btn"
                onClick={(event) => {
                  event.preventDefault();
                  handleNavigate("/workbench");
                }}
              >
                Go to Workbench
              </a>
            </div>
          </div>
        ) : !session ? (
          <div className="page-view">
            <section className="page-section" aria-busy={contextLoading}>
              {contextLoading ? (
                <>
                  <div className="skeleton-inline" aria-hidden="true">
                    <div className="skeleton-line" style={{ width: "40%", height: 18 }} />
                    <div className="skeleton-line" style={{ width: "90%" }} />
                    <div className="skeleton-line" style={{ width: "70%" }} />
                  </div>
                  <p className="small muted" role="status" aria-live="polite">
                    Authorizing tenant context; prior tenant records, selections and drafts are
                    cleared until the new token resolves.
                  </p>
                </>
              ) : (
                <div className="empty-state">
                  <h1>No authorized tenant context</h1>
                  <p className="small muted">
                    {sessionError ??
                      "Request an authorized demo identity to load tenant-scoped records. No cached tenant data is available."}
                  </p>
                </div>
              )}
            </section>
          </div>
        ) : session && api ? (
          route === "/workbench" ? (
            <WorkbenchView
              key={`${contextEpoch}-workbench`}
              api={api}
              session={session}
              contextEpoch={contextEpoch}
              contextSignal={contextSignal}
              isContextCurrent={isContextCurrent}
              unresolvedIntents={unresolvedIntents}
              decisionFeedback={decisionFeedback}
              caseRefreshNonce={caseRefreshNonce}
              onSubmitDecision={submitDecision}
              onRetryDecision={retryDecision}
              onClearDecisionError={clearDecisionError}
              onClearUnresolvedIntent={clearUnresolvedIntent}
              openCaseRequest={openCaseRequest}
            />
          ) : route === "/policy" ? (
            <PolicyView
              key={`${contextEpoch}-policy`}
              api={api}
              session={session}
              contextEpoch={contextEpoch}
              contextSignal={contextSignal}
              isContextCurrent={isContextCurrent}
              onDirtyChange={handlePolicyDirtyChange}
            />
          ) : (
            <EvalsView
              key={`${contextEpoch}-evals`}
              api={api}
              session={session}
              contextEpoch={contextEpoch}
              contextSignal={contextSignal}
              isContextCurrent={isContextCurrent}
              scorecard={scorecard}
              scorecardLoading={scorecardLoading}
              scorecardError={scorecardError}
              onReloadScorecard={reloadScorecard}
              beginScorecardRun={beginScorecardRun}
              commitScorecardRun={commitScorecardRun}
              isScorecardRunCurrent={isScorecardRunCurrent}
            />
          )
        ) : null}
      </main>

      {pendingGuard ? (
        <Modal
          variant="center"
          title="Unsaved policy changes"
          titleId="unsaved-policy-title"
          onClose={() => setPendingGuard(null)}
        >
          <p>{pendingGuard.description}</p>
          <p className="small muted">
            Stay to keep editing your policy draft. Discard changes to leave without saving;
            nothing is ever saved silently.
          </p>
          <div className="row">
            <button
              type="button"
              className="btn"
              onClick={() => setPendingGuard(null)}
            >
              Stay
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => {
                const action = pendingGuard.run;
                policyDirtyRef.current = false;
                setPendingGuard(null);
                action();
              }}
            >
              Discard changes
            </button>
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
