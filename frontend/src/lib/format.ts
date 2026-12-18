import type {
  CaseStatus,
  DecisionOutcome,
  DecisionType,
  EvalStatus,
  IdempotencyOutcome,
  InjectionStatus,
  Role,
  ScenarioId,
} from "../api/types";

export const ALL_CASE_STATUSES: CaseStatus[] = [
  "HITL_PAUSED",
  "AUTO_APPROVED",
  "APPROVED_POSTED",
  "POLICY_BLOCKED",
  "ESCALATED",
  "RESOLVED_SHORT_PAY",
  "RESOLVED_CREDIT_MEMO",
];

export const ROLES: Role[] = [
  "analyst",
  "finance_approver",
  "tenant_admin",
  "auditor",
];

export interface ScenarioOption {
  id: ScenarioId;
  label: string;
}

export const SCENARIO_OPTIONS: ScenarioOption[] = [
  { id: "clean_3way_auto_approve", label: "Clean 3-way auto-approve" },
  { id: "contract_tier_price_variance", label: "Contract-tier price variance" },
  { id: "partial_delivery_short_pay", label: "Partial delivery / short-pay" },
  { id: "duplicate_webhook_replay", label: "Duplicate webhook replay" },
  { id: "flaky_erp_503_schema_drift", label: "Flaky ERP 503 + schema drift" },
  { id: "prompt_injection_dispute_email", label: "Prompt-injection dispute email" },
];

export const DECISION_OPTIONS: { id: DecisionType; label: string; capability: string }[] = [
  { id: "APPROVE_POST", label: "Approve & Post to ERP", capability: "approve_post" },
  { id: "SHORT_PAY", label: "Short-Pay", capability: "short_pay" },
  { id: "REQUEST_CREDIT_MEMO", label: "Request Credit Memo", capability: "request_credit_memo" },
  { id: "ESCALATE", label: "Escalate", capability: "escalate" },
];

export function decisionLabel(decision: DecisionType): string {
  const found = DECISION_OPTIONS.find((item) => item.id === decision);
  return found ? found.label : decision;
}

export function caseStatusTone(status: string): "verified" | "review" | "blocked" | "muted" {
  switch (status) {
    case "AUTO_APPROVED":
    case "APPROVED_POSTED":
    case "RESOLVED_SHORT_PAY":
    case "RESOLVED_CREDIT_MEMO":
      return "verified";
    case "HITL_PAUSED":
    case "ESCALATED":
      return "review";
    case "POLICY_BLOCKED":
      return "blocked";
    default:
      return "muted";
  }
}

export function injectionStatusTone(status: InjectionStatus | string): "verified" | "review" | "blocked" | "muted" {
  if (status === "CLEAN") {
    return "verified";
  }
  if (status === "QUARANTINED" || status === "SCAN_UNAVAILABLE") {
    return "blocked";
  }
  return "muted";
}

export function evalStatusTone(status: EvalStatus | string): "verified" | "review" | "blocked" | "muted" {
  switch (status) {
    case "PASS":
      return "verified";
    case "FAIL":
      return "blocked";
    case "STALE":
    case "IN_PROGRESS":
    case "RUNNING":
    case "INCOMPLETE":
      return "review";
    default:
      return "muted";
  }
}

export function evalStatusLabel(status: EvalStatus | string): string {
  switch (status) {
    case "PASS":
      return "Pass";
    case "FAIL":
      return "Fail";
    case "STALE":
      return "Stale";
    case "IN_PROGRESS":
    case "RUNNING":
    case "INCOMPLETE":
      return "In progress";
    case "NOT_VERIFIED":
      return "Not verified";
    default:
      return String(status);
  }
}

export function idempotencyOutcomeLabel(outcome: IdempotencyOutcome | string): string {
  switch (outcome) {
    case "ACCEPTED":
      return "Accepted";
    case "REPLAY_IGNORED":
      return "Replay ignored";
    case "IN_FLIGHT":
      return "In flight";
    case "FAILED":
      return "Failed";
    case "UNKNOWN":
      return "Unknown";
    default:
      return String(outcome);
  }
}

export function idempotencyOutcomeTone(
  outcome: IdempotencyOutcome | string,
): "verified" | "review" | "blocked" | "muted" {
  switch (outcome) {
    case "ACCEPTED":
      return "verified";
    case "REPLAY_IGNORED":
      return "muted";
    case "IN_FLIGHT":
    case "UNKNOWN":
      return "review";
    case "FAILED":
      return "blocked";
    default:
      return "muted";
  }
}

export function decisionOutcomeLabel(outcome: DecisionOutcome | string): string {
  switch (outcome) {
    case "POSTED_TO_ERP":
      return "Posted to ERP";
    case "AWAITING_SECOND_APPROVER":
      return "Awaiting second approver";
    case "CREDIT_MEMO_REQUESTED":
      return "Credit memo requested";
    case "ESCALATED":
      return "Escalated";
    case "REPLAY_IGNORED":
      return "Replay ignored (existing outcome)";
    default:
      return String(outcome);
  }
}

export function parseDateSafe(value: string | null | undefined): Date | null {
  if (!value) {
    return null;
  }
  let candidate = value.trim();
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(candidate)) {
    candidate = candidate.replace(" ", "T");
  }
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/.test(candidate)) {
    candidate = `${candidate}Z`;
  }
  const parsed = new Date(candidate);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

function pad2(value: number): string {
  return value < 10 ? `0${value}` : String(value);
}

export function formatUtcDateTime(value: string | null | undefined): string {
  const date = parseDateSafe(value);
  if (!date) {
    return value ? value : "Not recorded";
  }
  return `${date.getUTCFullYear()}-${pad2(date.getUTCMonth() + 1)}-${pad2(
    date.getUTCDate(),
  )} ${pad2(date.getUTCHours())}:${pad2(date.getUTCMinutes())}:${pad2(
    date.getUTCSeconds(),
  )} UTC`;
}

export function formatLocalDateTime(value: string | null | undefined): string {
  const date = parseDateSafe(value);
  if (!date) {
    return value ? value : "Not recorded";
  }
  try {
    return date.toLocaleString(undefined, {
      year: "numeric",
      month: "short",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    return formatUtcDateTime(value);
  }
}

export function formatTimestampWithUtc(value: string | null | undefined): string {
  if (!value) {
    return "Not recorded";
  }
  const local = formatLocalDateTime(value);
  const utc = formatUtcDateTime(value);
  return local === utc ? utc : `${local} (${utc})`;
}

export function formatRelativeTime(value: string | null | undefined, nowMs: number = Date.now()): string {
  const date = parseDateSafe(value);
  if (!date) {
    return value ? value : "No SLA assigned";
  }
  const diffMs = date.getTime() - nowMs;
  const absMs = Math.abs(diffMs);
  const totalMinutes = Math.floor(absMs / 60000);
  const days = Math.floor(totalMinutes / 1440);
  const hours = Math.floor((totalMinutes % 1440) / 60);
  const minutes = totalMinutes % 60;
  let magnitude: string;
  if (days > 0) {
    magnitude = `${days}d ${hours}h`;
  } else if (hours > 0) {
    magnitude = `${hours}h ${minutes}m`;
  } else if (totalMinutes > 0) {
    magnitude = `${totalMinutes}m`;
  } else {
    magnitude = "under 1m";
  }
  if (diffMs < 0) {
    return `${magnitude} overdue`;
  }
  return `due in ${magnitude}`;
}

export function formatSlaExact(value: string | null | undefined): string {
  if (!value) {
    return "No SLA assigned";
  }
  const date = parseDateSafe(value);
  if (!date) {
    return value;
  }
  return `${formatLocalDateTime(value)} · ${formatUtcDateTime(value)}`;
}

export function formatDurationMs(durationMs: number): string {
  if (!Number.isFinite(durationMs)) {
    return "—";
  }
  return `${Math.max(0, Math.trunc(durationMs))} ms`;
}

export function formatInteger(value: number): string {
  if (!Number.isFinite(value)) {
    return "—";
  }
  return Math.trunc(value).toLocaleString();
}

export function formatCodeRevision(value: string | null | undefined): string {
  if (!value) {
    return "Not recorded";
  }
  return value.length > 12 ? value.slice(0, 12) : value;
}

export function hashPrefix(value: string | null | undefined, length: number = 12): string {
  if (!value) {
    return "Not recorded";
  }
  return value.length > length ? value.slice(0, length) : value;
}

export function safePrettyJson(value: unknown): string {
  if (value === null || value === undefined) {
    return "null";
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function apiErrorDetailText(detail: unknown): string {
  if (detail === null || detail === undefined) {
    return "";
  }
  if (typeof detail === "string") {
    return detail;
  }
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (item && typeof item === "object") {
          const record = item as Record<string, unknown>;
          const msg = typeof record.msg === "string" ? record.msg : safePrettyJson(item);
          const loc = Array.isArray(record.loc) ? record.loc.join(".") : "";
          return loc ? `${loc}: ${msg}` : msg;
        }
        return String(item);
      })
      .join("; ");
  }
  if (typeof detail === "object") {
    const record = detail as Record<string, unknown>;
    if (typeof record.message === "string") {
      return record.message;
    }
    return safePrettyJson(detail);
  }
  return String(detail);
}
