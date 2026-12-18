import {
  Check,
  CircleCheck,
  CircleX,
  Clock,
  Pause,
  ShieldCheck,
  ShieldExclamationPoint,
  ShieldQuestionMark,
  ShieldX,
  TriangleExclamationPoint,
} from "lucide-react";
import type { CaseStatus, EvalStatus, InjectionStatus } from "../api/types";
import {
  caseStatusTone,
  evalStatusLabel,
  evalStatusTone,
  idempotencyOutcomeLabel,
  idempotencyOutcomeTone,
  injectionStatusTone,
} from "../lib/format";

function toneClass(tone: "verified" | "review" | "blocked" | "muted"): string {
  return `badge badge-${tone}`;
}

export function CaseStatusIcon({ status }: { status: CaseStatus | string }) {
  const tone = caseStatusTone(status);
  if (tone === "verified") {
    return <CircleCheck size={14} aria-hidden="true" />;
  }
  if (tone === "blocked") {
    return <ShieldX size={14} aria-hidden="true" />;
  }
  if (tone === "review") {
    return status === "HITL_PAUSED" ? (
      <Pause size={14} aria-hidden="true" />
    ) : (
      <TriangleExclamationPoint size={14} aria-hidden="true" />
    );
  }
  return <Clock size={14} aria-hidden="true" />;
}

export function CaseStatusBadge({ status }: { status: CaseStatus | string }) {
  return (
    <span className={toneClass(caseStatusTone(status))}>
      <CaseStatusIcon status={status} />
      <span className="mono">{status}</span>
    </span>
  );
}

export function InjectionStatusBadge({ status }: { status: InjectionStatus | string }) {
  const tone = injectionStatusTone(status);
  return (
    <span className={toneClass(tone)}>
      {tone === "verified" ? (
        <Check size={14} aria-hidden="true" />
      ) : (
        <ShieldExclamationPoint size={14} aria-hidden="true" />
      )}
      <span className="mono">{status}</span>
    </span>
  );
}

export function EvalStatusBadge({ status }: { status: EvalStatus | string }) {
  const tone = evalStatusTone(status);
  let icon = <ShieldQuestionMark size={14} aria-hidden="true" />;
  if (status === "PASS") {
    icon = <ShieldCheck size={14} aria-hidden="true" />;
  } else if (status === "FAIL") {
    icon = <ShieldX size={14} aria-hidden="true" />;
  } else if (
    status === "STALE" ||
    status === "IN_PROGRESS" ||
    status === "RUNNING" ||
    status === "INCOMPLETE"
  ) {
    icon = <TriangleExclamationPoint size={14} aria-hidden="true" />;
  } else if (status === "NOT_VERIFIED") {
    icon = <ShieldQuestionMark size={14} aria-hidden="true" />;
  }
  return (
    <span className={toneClass(tone)}>
      {icon}
      <span>{evalStatusLabel(status)}</span>
    </span>
  );
}

export function RlsIsolationBadge({ status }: { status: EvalStatus | string }) {
  const normalized: EvalStatus =
    status === "PASS" || status === "FAIL" || status === "STALE" ? status : "NOT_VERIFIED";
  const tone = evalStatusTone(normalized);
  let icon = <ShieldQuestionMark size={14} aria-hidden="true" />;
  if (normalized === "PASS") {
    icon = <ShieldCheck size={14} aria-hidden="true" />;
  } else if (normalized === "FAIL") {
    icon = <ShieldX size={14} aria-hidden="true" />;
  } else if (normalized === "STALE") {
    icon = <TriangleExclamationPoint size={14} aria-hidden="true" />;
  }
  return (
    <span className={`${toneClass(tone)} rls-badge`} data-rls-status={normalized}>
      {icon}
      <span>RLS isolation: {evalStatusLabel(normalized)}</span>
    </span>
  );
}

export function IdempotencyOutcomeBadge({ outcome }: { outcome: string }) {
  const tone = idempotencyOutcomeTone(outcome);
  let icon = <Clock size={14} aria-hidden="true" />;
  if (outcome === "ACCEPTED") {
    icon = <Check size={14} aria-hidden="true" />;
  } else if (outcome === "REPLAY_IGNORED") {
    icon = <CircleCheck size={14} aria-hidden="true" />;
  } else if (outcome === "FAILED") {
    icon = <CircleX size={14} aria-hidden="true" />;
  }
  return (
    <span className={toneClass(tone)}>
      {icon}
      <span>{idempotencyOutcomeLabel(outcome)}</span>
    </span>
  );
}
