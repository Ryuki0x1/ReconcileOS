import {
  Check,
  CircleX,
  Clock,
  ExternalLink,
  Pause,
  TriangleExclamationPoint,
} from "lucide-react";
import type { TimelineEventResponse } from "../api/types";
import {
  formatDurationMs,
  formatTimestampWithUtc,
  parseDateSafe,
} from "../lib/format";

interface TimelineProps {
  events: TimelineEventResponse[];
  allowedActionReadAudit: boolean;
}

function providerLabel(provider: string): string {
  if (provider === "mock") {
    return "Mock";
  }
  if (provider === "azure") {
    return "Azure";
  }
  return provider;
}

function StateBadge({ state }: { state: string }) {
  const normalized = state.toLowerCase();
  if (normalized === "completed") {
    return (
      <span className="badge badge-verified">
        <Check size={14} aria-hidden="true" />
        <span className="mono">{state}</span>
      </span>
    );
  }
  if (normalized === "failed") {
    return (
      <span className="badge badge-blocked">
        <CircleX size={14} aria-hidden="true" />
        <span className="mono">{state}</span>
      </span>
    );
  }
  if (normalized === "paused") {
    return (
      <span className="badge badge-review">
        <Pause size={14} aria-hidden="true" />
        <span className="mono">{state}</span>
      </span>
    );
  }
  return (
    <span className="badge badge-muted">
      <Clock size={14} aria-hidden="true" />
      <span className="mono">{state}</span>
    </span>
  );
}

function interruptTime(value: unknown): string {
  if (typeof value === "string" && parseDateSafe(value)) {
    return formatTimestampWithUtc(value);
  }
  return typeof value === "string" && value !== "" ? value : "Not supplied";
}

export function Timeline({ events, allowedActionReadAudit }: TimelineProps) {
  const ordered = [...events].sort((a, b) => a.cursor_seq - b.cursor_seq);

  return (
    <section className="section-card" aria-labelledby="timeline-heading">
      <div className="section-heading-row">
        <h2 id="timeline-heading">LangGraph execution timeline</h2>
        <span className="small muted">
          Deterministic outcomes are separated from model provider narration
        </span>
      </div>
      {ordered.length === 0 ? (
        <div className="empty-state">
          <h3>No execution events yet</h3>
          <p className="small muted">
            Workflow nodes appear here as durable events are recorded. Durations come from server
            event data, never animated counters.
          </p>
        </div>
      ) : (
        <ol className="timeline-list">
          {ordered.map((event) => {
            const isPaused =
              event.state.toLowerCase() === "paused" || event.interrupt_payload !== null;
            const interrupt = event.interrupt_payload;
            const traceAllowed = allowedActionReadAudit;
            return (
              <li key={`${event.cursor_seq}-${event.node_name}`} className="timeline-item">
                <span className="timeline-seq tabular">{event.cursor_seq}</span>
                <div className="timeline-body">
                  <div className="timeline-title-row">
                    <span className="timeline-node">{event.node_name}</span>
                    <StateBadge state={event.state} />
                    <span className="badge badge-muted mono">verdict: {event.verdict}</span>
                    <span className="small muted">Attempt {event.attempt}</span>
                  </div>
                  <div className="timeline-meta tabular">
                    <span>Started {formatTimestampWithUtc(event.started_at)}</span>
                    <span>Duration {formatDurationMs(event.duration_ms)}</span>
                    <span>Provider {providerLabel(event.provider)}</span>
                    {event.trace_id ? (
                      <span className="break-anywhere">Trace {event.trace_id}</span>
                    ) : null}
                    {event.trace_url && traceAllowed ? (
                      <a
                        href={event.trace_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="link-button"
                      >
                        <ExternalLink size={14} aria-hidden="true" />
                        Open trace
                      </a>
                    ) : null}
                  </div>
                  <p className="timeline-reason">{event.reason}</p>
                  {isPaused ? (
                    <div className="interrupt-marker" role="status">
                      <Pause size={16} aria-hidden="true" className="tone-review" />
                      <div className="interrupt-body">
                        <strong>interrupt() pause marker — awaiting human approval</strong>
                        <span>
                          <strong>Required role:</strong>{" "}
                          <span className="mono">
                            {typeof interrupt?.required_role === "string"
                              ? interrupt.required_role
                              : "Not supplied"}
                          </span>
                        </span>
                        <span>
                          <strong>Policy reason:</strong>{" "}
                          {typeof interrupt?.policy_reason === "string"
                            ? interrupt.policy_reason
                            : "Not supplied"}
                        </span>
                        <span className="break-anywhere">
                          <strong>Checkpoint ref:</strong>{" "}
                          <span className="mono">
                            {typeof interrupt?.checkpoint_ref === "string"
                              ? interrupt.checkpoint_ref
                              : "Not supplied"}
                          </span>
                        </span>
                        <span>
                          <strong>Last durable update:</strong> {interruptTime(event.started_at)}
                        </span>
                      </div>
                    </div>
                  ) : null}
                  {event.erp_attempts && event.erp_attempts.length > 0 ? (
                    <div>
                      <div className="small muted">
                        <TriangleExclamationPoint size={12} aria-hidden="true" /> ERP attempts and
                        retries ({event.erp_attempts.length})
                      </div>
                      <ul className="erp-attempts">
                        {event.erp_attempts.map((attempt, index) => (
                          <li key={`${attempt.operation}-${attempt.attempt}-${index}`}>
                            ERP {attempt.operation} attempt {attempt.attempt} · HTTP{" "}
                            {attempt.status_code === null ? "—" : attempt.status_code} · schema{" "}
                            {attempt.schema_version ?? "—"}
                            {attempt.schema_normalized ? " (normalized)" : ""} ·{" "}
                            {formatDurationMs(attempt.duration_ms)} — {attempt.detail}
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
