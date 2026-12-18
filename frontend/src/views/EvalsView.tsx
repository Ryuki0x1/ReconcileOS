import { useRef, useState } from "react";
import { Lock, Play, RefreshCw, TriangleExclamationPoint } from "lucide-react";
import type { ApiClient } from "../api/client";
import { ApiError, isRequestAborted } from "../api/client";
import type { DemoTokenResponse, EvalRunSummary, EvalScorecard } from "../api/types";
import { createLinkedAbort } from "../lib/abort";
import {
  apiErrorDetailText,
  formatInteger,
  formatTimestampWithUtc,
} from "../lib/format";
import { EvalStatusBadge } from "../components/StatusBadge";

interface EvalsViewProps {
  api: ApiClient;
  session: DemoTokenResponse;
  contextEpoch: number;
  contextSignal: AbortSignal;
  isContextCurrent: (epoch: number, signal?: AbortSignal) => boolean;
  scorecard: EvalScorecard | null;
  scorecardLoading: boolean;
  scorecardError: string | null;
  onReloadScorecard: () => void;
  beginScorecardRun: (epoch: number) => number | null;
  commitScorecardRun: (scorecard: EvalScorecard, epoch: number, runGen: number) => void;
  isScorecardRunCurrent: (epoch: number, runGen: number) => boolean;
}

function falseApprovalCell(run: EvalRunSummary): string {
  if (run.unsafe_eligible_cases === 0) {
    return "No eligible cases";
  }
  return `${formatInteger(run.false_approvals)} / ${formatInteger(run.unsafe_eligible_cases)} unsafe eligible cases`;
}

function targetCell(run: EvalRunSummary | null): string {
  return `Target: ${run ? run.target_false_approval_rate : "0.00%"}`;
}

export function EvalsView({
  api,
  session,
  contextEpoch,
  contextSignal,
  isContextCurrent,
  scorecard,
  scorecardLoading,
  scorecardError,
  onReloadScorecard,
  beginScorecardRun,
  commitScorecardRun,
  isScorecardRunCurrent,
}: EvalsViewProps) {
  const [running, setRunning] = useState(false);
  const runningRef = useRef(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [runErrorMeta, setRunErrorMeta] = useState<{ code?: string; correlationId?: string }>({});
  const [runAnnouncement, setRunAnnouncement] = useState("");

  const canReadScorecard = session.capabilities.read_scorecard === true;
  const canRunEvals = session.capabilities.run_evals === true;
  const runLockReason = session.lock_reasons.run_evals ?? "Read-only auditor cannot mutate";

  const handleRunEval = async () => {
    if (running || runningRef.current || !canRunEvals) {
      return;
    }
    const epoch = contextEpoch;
    const runGen = beginScorecardRun(epoch);
    if (runGen === null) {
      runningRef.current = false;
      setRunning(false);
      return;
    }
    runningRef.current = true;
    setRunning(true);
    setRunError(null);
    setRunErrorMeta({});
    setRunAnnouncement("Running Golden Eval...");
    const linked = createLinkedAbort(contextSignal);
    try {
      const updated = await api.runEvals({ signal: linked.controller.signal });
      if (
        !isContextCurrent(epoch, linked.controller.signal) ||
        !isScorecardRunCurrent(epoch, runGen)
      ) {
        return;
      }
      commitScorecardRun(updated, epoch, runGen);
      runningRef.current = false;
      setRunning(false);
      setRunAnnouncement(
        updated.latest_golden_eval
          ? `Golden Eval completed with status ${updated.latest_golden_eval.status}.`
          : "Golden Eval completed.",
      );
    } catch (caught: unknown) {
      if (
        isRequestAborted(caught) ||
        !isContextCurrent(epoch, linked.controller.signal) ||
        !isScorecardRunCurrent(epoch, runGen)
      ) {
        return;
      }
      runningRef.current = false;
      setRunning(false);
      setRunAnnouncement("Golden Eval run failed.");
      if (caught instanceof ApiError) {
        const detailText = apiErrorDetailText(caught.body.detail);
        if (caught.status === 404) {
          setRunError(
            `Running evaluations requires demo mode. ${caught.body.message}${detailText ? ` ${detailText}` : ""}`,
          );
          setRunErrorMeta({ code: caught.body.error_code, correlationId: caught.body.correlation_id || undefined });
        } else if (caught.status === 403) {
          setRunError(`Evaluation run denied: ${caught.body.message}${detailText ? ` ${detailText}` : ""}`);
          setRunErrorMeta({ code: caught.body.error_code, correlationId: caught.body.correlation_id || undefined });
        } else {
          setRunError(
            `${caught.body.message}${detailText ? ` ${detailText}` : ""}`,
          );
          setRunErrorMeta({ code: caught.body.error_code, correlationId: caught.body.correlation_id || undefined });
        }
      } else {
        setRunError("Golden Eval run failed unexpectedly. Existing scorecard evidence is unchanged.");
      }
    } finally {
      runningRef.current = false;
      linked.cleanup();
      if (isContextCurrent(epoch)) {
        setRunning(false);
      }
    }
  };

  const latest = scorecard?.latest_golden_eval ?? null;
  const rls = scorecard?.rls_verification ?? null;
  const history = scorecard?.history ?? [];

  if (!canReadScorecard) {
    return (
      <div className="page-view">
        <header className="page-header">
          <h1>Eval &amp; guardrails</h1>
          <p>Golden Eval Gate and RLS isolation verification evidence for this tenant.</p>
        </header>
        <div className="banner banner-review" role="status">
          <Lock size={16} aria-hidden="true" />
          <div className="banner-body">
            <strong>Eval read permission required</strong>
            <span className="small">
              Current role cannot read the evaluation scorecard for tenant{" "}
              {session.tenant.name}.
            </span>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="page-view">
      <header className="page-header">
        <div className="row-between">
          <div className="stack">
            <h1>Eval &amp; guardrails</h1>
            <p>
              Golden Eval Gate and RLS isolation verification evidence for{" "}
              {session.tenant.name} (<span className="mono">{session.tenant.short_code}</span>).
              Targets are shown separately from observed server-run results.
            </p>
          </div>
          <div className="stack">
            <button
              type="button"
              className="btn"
              onClick={() => void handleRunEval()}
              disabled={running || !canRunEvals}
            >
              <Play size={14} aria-hidden="true" />
              {running ? "Running evaluation..." : "Run Golden Eval"}
            </button>
            {!canRunEvals ? (
              <span className="decision-lock">
                <Lock size={14} aria-hidden="true" className="tone-blocked" />
                <span>Locked: {runLockReason}</span>
              </span>
            ) : null}
          </div>
        </div>
        <p className="visually-hidden" role="status" aria-live="polite">
          {runAnnouncement}
        </p>
      </header>

      {runError ? (
        <div className="banner banner-blocked" role="alert">
          <TriangleExclamationPoint size={16} aria-hidden="true" />
          <div className="banner-body">
            <strong>Evaluation run failed</strong>
            <span className="break-anywhere">{runError}</span>
            {runErrorMeta.code ? (
              <span className="small muted">
                Code: <span className="mono">{runErrorMeta.code}</span>
                {runErrorMeta.correlationId ? (
                  <>
                    {" "}
                    · Correlation: <span className="mono">{runErrorMeta.correlationId}</span>
                  </>
                ) : null}
              </span>
            ) : null}
            <span className="small muted">
              A failed run never counts as a pass; existing completed evidence is preserved.
            </span>
          </div>
        </div>
      ) : null}

      {scorecardError && !scorecard ? (
        <section className="page-section">
          <div className="banner banner-blocked" role="alert">
            <TriangleExclamationPoint size={16} aria-hidden="true" />
            <div className="banner-body">
              <strong>Eval scorecard unavailable</strong>
              <span className="break-anywhere">{scorecardError}</span>
              <div>
                <button
                  type="button"
                  className="btn btn-secondary btn-small"
                  onClick={onReloadScorecard}
                >
                  <RefreshCw size={14} aria-hidden="true" />
                  Retry scorecard
                </button>
              </div>
            </div>
          </div>
        </section>
      ) : scorecardLoading && !scorecard ? (
        <section className="page-section" aria-busy="true" aria-label="Loading evaluation scorecard">
          <div className="skeleton-inline" aria-hidden="true">
            <div className="skeleton-line" style={{ width: "35%", height: 18 }} />
            <div className="skeleton-line" style={{ width: "100%", height: 44 }} />
            <div className="skeleton-line" style={{ width: "70%" }} />
            <div className="skeleton-line" style={{ width: "85%" }} />
          </div>
          <span className="small muted">Loading Golden Eval scorecard and RLS verification...</span>
        </section>
      ) : scorecard ? (
        <>
          {scorecardError ? (
            <div className="banner banner-blocked" role="alert">
              <TriangleExclamationPoint size={16} aria-hidden="true" />
              <div className="banner-body">
                <strong>Scorecard refresh failed; showing last loaded server evidence</strong>
                <span className="break-anywhere">{scorecardError}</span>
                <div>
                  <button
                    type="button"
                    className="btn btn-secondary btn-small"
                    onClick={onReloadScorecard}
                  >
                    <RefreshCw size={14} aria-hidden="true" />
                    Retry scorecard
                  </button>
                </div>
              </div>
            </div>
          ) : null}

          <section className="page-section" aria-labelledby="golden-eval-heading">
            <div className="section-heading-row">
              <h2 id="golden-eval-heading">Latest Golden Eval</h2>
              {latest ? (
                <span className="small muted break-anywhere">
                  Run <span className="mono">{latest.run_id}</span>
                </span>
              ) : (
                <span className="small muted">No completed Golden Eval run</span>
              )}
            </div>
            <div
              className="table-scroll"
              role="region"
              aria-label="Latest Golden Eval result, scrolls horizontally"
              tabIndex={0}
            >
              <table className="data-table">
                <caption>
                  Latest Golden Eval result. Observed false approvals and unsafe eligible cases are
                  shown separately from the 0.00% target.
                </caption>
                <thead>
                  <tr>
                    <th scope="col">Status</th>
                    <th scope="col">Passed / total</th>
                    <th scope="col">False approvals / unsafe eligible cases</th>
                    <th scope="col">Target</th>
                    <th scope="col">Provider</th>
                    <th scope="col">Code revision</th>
                    <th scope="col">Policy version</th>
                    <th scope="col">Dataset version</th>
                    <th scope="col">Completed</th>
                  </tr>
                </thead>
                <tbody>
                  {latest ? (
                    <tr>
                      <td>
                        <EvalStatusBadge status={latest.status} />
                      </td>
                      <td className="num">
                        {formatInteger(latest.passed)} / {formatInteger(latest.total)}
                      </td>
                      <td>{falseApprovalCell(latest)}</td>
                      <td className="mono">{targetCell(latest)}</td>
                      <td className="mono">{latest.provider}</td>
                      <td className="mono break-cell">{latest.code_revision}</td>
                      <td className="mono">v{latest.policy_version}</td>
                      <td className="mono break-cell">{latest.dataset_version}</td>
                      <td>{formatTimestampWithUtc(latest.completed_at)}</td>
                    </tr>
                  ) : (
                    <tr>
                      <td>
                        <span className="badge badge-muted">Not run</span>
                      </td>
                      <td>Not run</td>
                      <td>Not run</td>
                      <td className="mono">Target: 0.00%</td>
                      <td>Not run</td>
                      <td>Not run</td>
                      <td>Not run</td>
                      <td>Not run</td>
                      <td>Not run</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
            <p className="small muted">
              Zero denominator displays <strong>No eligible cases</strong>; a missing completed run
              displays <strong>Not run</strong>; an incomplete run displays{" "}
              <strong>In progress</strong>. Only completed server evidence can show Pass.
            </p>
          </section>

          <section className="page-section" aria-labelledby="rls-verification-heading">
            <div className="section-heading-row">
              <h2 id="rls-verification-heading">RLS Verification</h2>
              <span className="small muted">
                Header isolation badge is driven strictly by this server status
              </span>
            </div>
            <details className="rls-details">
              <summary>
                {rls ? (
                  <EvalStatusBadge status={rls.status} />
                ) : (
                  <span className="badge badge-muted">Not verified</span>
                )}
                <span>RLS isolation verification details</span>
                <span className="small muted">Expand for revision, tenants and counts</span>
              </summary>
              <div className="rls-details-body">
                {rls ? (
                  <dl className="readonly-rules">
                    <dt>Status</dt>
                    <dd>
                      <EvalStatusBadge status={rls.status} />
                    </dd>
                    <dt>Suite revision</dt>
                    <dd className="mono break-anywhere">{rls.suite_revision ?? "Not recorded"}</dd>
                    <dt>Tested tenants</dt>
                    <dd className="break-anywhere">
                      {rls.tested_tenants.length > 0
                        ? rls.tested_tenants.join(", ")
                        : "None recorded"}
                    </dd>
                    <dt>Passed checks</dt>
                    <dd className="mono tabular">{formatInteger(rls.passed_checks)}</dd>
                    <dt>Failed checks</dt>
                    <dd className="mono tabular">{formatInteger(rls.failed_checks)}</dd>
                    <dt>Last run</dt>
                    <dd>
                      {rls.last_run_at ? formatTimestampWithUtc(rls.last_run_at) : "Never"}
                    </dd>
                  </dl>
                ) : (
                  <p className="small muted">No RLS verification record is available.</p>
                )}
                <p className="small muted">
                  Freshness requires matching code, policy and dataset revisions; missing revision
                  metadata remains unverified. Only completed server test evidence earns{" "}
                  <strong>RLS isolation: Pass</strong>; tenant switching alone never proves RLS.
                  Restricted details never expose another tenant&apos;s records.
                </p>
              </div>
            </details>
          </section>

          <section className="page-section" aria-labelledby="eval-history-heading">
            <div className="section-heading-row">
              <h2 id="eval-history-heading">Run history</h2>
              <span className="small muted">Most recent server-persisted evaluation runs</span>
            </div>
            {history.length === 0 ? (
              <div className="empty-state">
                <h3>No evaluation runs recorded yet</h3>
                <p className="small muted">
                  Completed Golden Eval and RLS verification runs will appear here. A missing run is
                  never displayed as a pass.
                </p>
              </div>
            ) : (
              <div
                className="table-scroll"
                role="region"
                aria-label="Evaluation run history, scrolls horizontally"
                tabIndex={0}
              >
                <table className="data-table">
                  <caption>Evaluation run history, most recent first.</caption>
                  <thead>
                    <tr>
                      <th scope="col">Run ID</th>
                      <th scope="col">Type</th>
                      <th scope="col">Status</th>
                      <th scope="col">Provider</th>
                      <th scope="col">Policy / dataset</th>
                      <th scope="col">Passed / total</th>
                      <th scope="col">False approvals / unsafe eligible</th>
                      <th scope="col">Code revision</th>
                      <th scope="col">Completed</th>
                    </tr>
                  </thead>
                  <tbody>
                    {history.map((run) => (
                      <tr key={run.run_id}>
                        <td className="mono break-cell">{run.run_id}</td>
                        <td className="mono">{run.run_type}</td>
                        <td>
                          <EvalStatusBadge status={run.status} />
                        </td>
                        <td className="mono">{run.provider}</td>
                        <td className="mono">
                          v{run.policy_version} / {run.dataset_version}
                        </td>
                        <td className="num">
                          {formatInteger(run.passed)} / {formatInteger(run.total)}
                        </td>
                        <td>{falseApprovalCell(run)}</td>
                        <td className="mono break-cell">{run.code_revision}</td>
                        <td>{formatTimestampWithUtc(run.completed_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      ) : !scorecardError ? (
        <section className="page-section">
          <div className="empty-state">
            <h3>Not run</h3>
            <p className="small muted">
              No completed Golden Eval evidence has been loaded for this tenant yet.
            </p>
          </div>
        </section>
      ) : null}
    </div>
  );
}
