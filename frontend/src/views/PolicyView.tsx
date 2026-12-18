import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  Check,
  Lock,
  RefreshCw,
  RotateCcw,
  TriangleExclamationPoint,
} from "lucide-react";
import type { ApiClient } from "../api/client";
import { ApiError, isRequestAborted } from "../api/client";
import type {
  DemoTokenResponse,
  PolicyUpdate,
  TenantPolicy,
  ThresholdCombinationMode,
} from "../api/types";
import { createLinkedAbort } from "../lib/abort";
import { compareDecimalStrings, isValidDecimalString } from "../lib/decimal";
import { apiErrorDetailText, formatTimestampWithUtc } from "../lib/format";

interface PolicyViewProps {
  api: ApiClient;
  session: DemoTokenResponse;
  contextEpoch: number;
  contextSignal: AbortSignal;
  isContextCurrent: (epoch: number, signal?: AbortSignal) => boolean;
  onDirtyChange: (dirty: boolean) => void;
}

interface PolicyDraft {
  autoApproveMaxAmount: string;
  autoApproveMaxPct: string;
  thresholdMode: ThresholdCombinationMode;
  dualApprovalThresholdAmount: string;
}

interface PolicyConflict {
  currentVersion: number | null;
  message: string;
}

function draftFromPolicy(policy: TenantPolicy): PolicyDraft {
  return {
    autoApproveMaxAmount: policy.auto_approve_max_amount,
    autoApproveMaxPct: policy.auto_approve_max_pct,
    thresholdMode: policy.threshold_combination_mode,
    dualApprovalThresholdAmount: policy.dual_approval_threshold_amount,
  };
}

function isDraftDirty(policy: TenantPolicy | null, draft: PolicyDraft): boolean {
  if (!policy) {
    return false;
  }
  return (
    draft.autoApproveMaxAmount !== policy.auto_approve_max_amount ||
    draft.autoApproveMaxPct !== policy.auto_approve_max_pct ||
    draft.thresholdMode !== policy.threshold_combination_mode ||
    draft.dualApprovalThresholdAmount !== policy.dual_approval_threshold_amount
  );
}

function validateMoneyField(
  value: string,
  label: string,
  upperExclusive: string,
): string | null {
  if (!isValidDecimalString(value)) {
    return `${label} must be a valid decimal string.`;
  }
  if (compareDecimalStrings(value, "0") < 0) {
    return `${label} must be zero or greater.`;
  }
  if (!/^\d+(?:\.\d{1,4})?$/.test(value)) {
    return `${label} allows digits and at most four decimal places.`;
  }
  if (compareDecimalStrings(value, upperExclusive) >= 0) {
    return `${label} must be less than ${upperExclusive}.`;
  }
  return null;
}

function validateDraft(draft: PolicyDraft): Record<string, string> {
  const errors: Record<string, string> = {};
  const amountError = validateMoneyField(
    draft.autoApproveMaxAmount,
    "Auto-approve amount threshold",
    "100000000000000",
  );
  if (amountError) {
    errors.autoApproveMaxAmount = amountError;
  }
  const pctError = validateMoneyField(
    draft.autoApproveMaxPct,
    "Auto-approve percentage threshold",
    "1000",
  );
  if (pctError) {
    errors.autoApproveMaxPct = pctError;
  }
  const dualError = validateMoneyField(
    draft.dualApprovalThresholdAmount,
    "Dual-approval threshold",
    "100000000000000",
  );
  if (dualError) {
    errors.dualApprovalThresholdAmount = dualError;
  }
  return errors;
}

export function PolicyView({
  api,
  session,
  contextEpoch,
  contextSignal,
  isContextCurrent,
  onDirtyChange,
}: PolicyViewProps) {
  const [policy, setPolicy] = useState<TenantPolicy | null>(null);
  const [draft, setDraft] = useState<PolicyDraft>({
    autoApproveMaxAmount: "",
    autoApproveMaxPct: "",
    thresholdMode: "AND",
    dualApprovalThresholdAmount: "",
  });
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadNonce, setLoadNonce] = useState(0);
  const [saving, setSaving] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveErrorMeta, setSaveErrorMeta] = useState<{ code?: string; correlationId?: string }>({});
  const [conflict, setConflict] = useState<PolicyConflict | null>(null);
  const [saveSuccess, setSaveSuccess] = useState<string | null>(null);
  const savingRef = useRef(false);

  const canEdit = session.capabilities.edit_tenant_policy === true;
  const editLockReason =
    session.lock_reasons.edit_tenant_policy ?? "Editing requires tenant_admin";

  useEffect(() => {
    let active = true;
    const epoch = contextEpoch;
    const linked = createLinkedAbort(contextSignal);
    setLoading(true);
    setLoadError(null);
    setPolicy(null);
    api
      .getPolicy({ signal: linked.controller.signal })
      .then((response) => {
        if (!active || !isContextCurrent(epoch, linked.controller.signal)) {
          return;
        }
        setPolicy(response);
        setDraft(draftFromPolicy(response));
        setLoading(false);
        setFieldErrors({});
        setSaveError(null);
        setSaveErrorMeta({});
        setConflict(null);
        setSaveSuccess(null);
      })
      .catch((caught: unknown) => {
        if (!active || isRequestAborted(caught) || !isContextCurrent(epoch, linked.controller.signal)) {
          return;
        }
        setLoading(false);
        if (caught instanceof ApiError) {
          const detailText = apiErrorDetailText(caught.body.detail);
          setLoadError(
            `${caught.body.message}${detailText ? ` ${detailText}` : ""}${
              caught.body.correlation_id ? ` (correlation ${caught.body.correlation_id})` : ""
            }`,
          );
        } else {
          setLoadError("Tenant policy could not be loaded.");
        }
      });
    return () => {
      active = false;
      linked.controller.abort();
      linked.cleanup();
    };
  }, [api, contextEpoch, contextSignal, isContextCurrent, loadNonce]);

  const dirty = useMemo(() => isDraftDirty(policy, draft), [policy, draft]);

  useEffect(() => {
    onDirtyChange(dirty);
  }, [dirty, onDirtyChange]);

  useEffect(() => {
    return () => {
      onDirtyChange(false);
    };
  }, [onDirtyChange]);

  useEffect(() => {
    if (!dirty) {
      return;
    }
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [dirty]);

  const updateDraft = useCallback(
    <K extends keyof PolicyDraft>(field: K, value: PolicyDraft[K]) => {
      setDraft((previous) => ({ ...previous, [field]: value }));
      setFieldErrors((previous) => {
        if (!(field in previous)) {
          return previous;
        }
        const next = { ...previous };
        delete next[field];
        return next;
      });
      setSaveSuccess(null);
    },
    [],
  );

  const resetDraft = () => {
    if (!policy) {
      return;
    }
    setDraft(draftFromPolicy(policy));
    setFieldErrors({});
    setSaveError(null);
    setSaveErrorMeta({});
    setSaveSuccess(null);
  };

  const reloadPolicy = () => {
    setConflict(null);
    setLoadNonce((value) => value + 1);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!policy || !canEdit || saving || savingRef.current) {
      return;
    }
    const errors = validateDraft(draft);
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      setSaveError(null);
      setSaveErrorMeta({});
      return;
    }
    savingRef.current = true;
    setFieldErrors({});
    setSaveError(null);
    setSaveErrorMeta({});
    setSaveSuccess(null);
    setSaving(true);
    const payload: PolicyUpdate = {
      expected_version: policy.version,
      auto_approve_max_amount: draft.autoApproveMaxAmount,
      auto_approve_max_pct: draft.autoApproveMaxPct,
      threshold_combination_mode: draft.thresholdMode,
      inclusive_bounds: true,
      dual_approval_threshold_amount: draft.dualApprovalThresholdAmount,
      required_approvals_high_value: 2,
      eligible_approver_roles: ["finance_approver"],
    };
    const epoch = contextEpoch;
    const linked = createLinkedAbort(contextSignal);
    try {
      const updated = await api.updatePolicy(payload, {
        signal: linked.controller.signal,
      });
      if (!isContextCurrent(epoch, linked.controller.signal)) {
        return;
      }
      setPolicy(updated);
      setDraft(draftFromPolicy(updated));
      setConflict(null);
      setSaving(false);
      setSaveSuccess(
        `Policy saved as version v${updated.version}. The server records a POLICY_UPDATED audit event; paused cases are not silently resumed and re-evaluate on resume only.`,
      );
    } catch (caught: unknown) {
      if (isRequestAborted(caught) || !isContextCurrent(epoch, linked.controller.signal)) {
        return;
      }
      setSaving(false);
      if (caught instanceof ApiError) {
        if (caught.status === 409 && caught.body.error_code === "POLICY_VERSION_CONFLICT") {
          let currentVersion: number | null = null;
          if (caught.body.detail && typeof caught.body.detail === "object") {
            const record = caught.body.detail as Record<string, unknown>;
            if (typeof record.current_version === "number") {
              currentVersion = record.current_version;
            }
          }
          setConflict({
            currentVersion,
            message: caught.body.message || "Policy version conflict",
          });
          return;
        }
        const detailText = apiErrorDetailText(caught.body.detail);
        setSaveError(
          caught.status === 403
            ? `Editing requires tenant_admin. ${caught.body.message}`
            : `${caught.body.message}${detailText ? ` ${detailText}` : ""}`,
        );
        setSaveErrorMeta({
          code: caught.body.error_code,
          correlationId: caught.body.correlation_id || undefined,
        });
        return;
      }
      setSaveError("Policy update failed unexpectedly. Draft values were preserved.");
    } finally {
      savingRef.current = false;
      linked.cleanup();
      if (isContextCurrent(epoch)) {
        setSaving(false);
      }
    }
  };

  if (loading && !policy) {
    return (
      <div className="page-view">
        <header className="page-header">
          <h1>Tenant policy</h1>
          <p>
            Deterministic auto-approve, threshold and dual-approval guardrails for{" "}
            {session.tenant.name} (<span className="mono">{session.tenant.short_code}</span>).
          </p>
        </header>
        <section className="page-section" aria-busy="true" aria-label="Loading tenant policy">
          <div className="skeleton-inline" aria-hidden="true">
            <div className="skeleton-line" style={{ width: "30%", height: 18 }} />
            <div className="skeleton-line" style={{ width: "90%" }} />
            <div className="skeleton-line" style={{ width: "75%" }} />
            <div className="skeleton-line" style={{ width: "85%" }} />
            <div className="skeleton-line" style={{ width: "60%" }} />
          </div>
          <span className="small muted">Loading tenant policy...</span>
        </section>
      </div>
    );
  }

  if (loadError && !policy) {
    return (
      <div className="page-view">
        <header className="page-header">
          <h1>Tenant policy</h1>
          <p>
            Deterministic auto-approve, threshold and dual-approval guardrails for{" "}
            {session.tenant.name} (<span className="mono">{session.tenant.short_code}</span>).
          </p>
        </header>
        <section className="page-section">
          <div className="banner banner-blocked" role="alert">
            <TriangleExclamationPoint size={16} aria-hidden="true" />
            <div className="banner-body">
              <strong>Tenant policy unavailable</strong>
              <span className="break-anywhere">{loadError}</span>
              <div>
                <button
                  type="button"
                  className="btn btn-secondary btn-small"
                  onClick={() => setLoadNonce((value) => value + 1)}
                >
                  <RefreshCw size={14} aria-hidden="true" />
                  Retry policy load
                </button>
              </div>
            </div>
          </div>
        </section>
      </div>
    );
  }

  if (!policy) {
    return null;
  }

  return (
    <div className="page-view">
      <header className="page-header">
        <h1>Tenant policy</h1>
        <p>
          Deterministic auto-approve, threshold and dual-approval guardrails for{" "}
          {session.tenant.name} (<span className="mono">{session.tenant.short_code}</span>). Policy
          changes are versioned; paused cases re-evaluate on resume only.
        </p>
      </header>

      <section className="page-section" aria-labelledby="policy-context-heading">
        <div className="section-heading-row">
          <h2 id="policy-context-heading">Active policy</h2>
          <span className="badge badge-muted mono">version v{policy.version}</span>
        </div>
        <p className="small muted">
          Tenant: <strong>{session.tenant.name}</strong> (
          <span className="mono">{session.tenant.short_code}</span>) · Tenant ID:{" "}
          <span className="mono break-anywhere">{policy.tenant_id}</span>
        </p>
        <dl className="readonly-rules">
          <dt>Active version</dt>
          <dd className="mono">v{policy.version}</dd>
          <dt>Effective date / last update</dt>
          <dd>{formatTimestampWithUtc(policy.updated_at)}</dd>
          <dt>Last editor</dt>
          <dd className="mono break-anywhere">{policy.updated_by}</dd>
        </dl>
      </section>

      {!canEdit ? (
        <div className="banner banner-review" role="status">
          <Lock size={16} aria-hidden="true" />
          <div className="banner-body">
            <strong>Editing requires tenant_admin</strong>
            <span className="small">
              Read-only view for role <span className="mono">{session.actor.role}</span>.{" "}
              {editLockReason !== "Editing requires tenant_admin" ? editLockReason : ""}
            </span>
          </div>
        </div>
      ) : null}

      {saveSuccess ? (
        <div className="banner banner-verified" role="status">
          <Check size={16} aria-hidden="true" />
          <div className="banner-body">
            <strong>Policy updated</strong>
            <span>{saveSuccess}</span>
          </div>
        </div>
      ) : null}

      {conflict ? (
        <div className="banner banner-blocked" role="alert">
          <TriangleExclamationPoint size={16} aria-hidden="true" />
          <div className="banner-body">
            <strong>
              Policy version conflict (POLICY_VERSION_CONFLICT)
              {conflict.currentVersion !== null
                ? `: server version v${conflict.currentVersion}`
                : ""}
            </strong>
            <span>
              {conflict.message}. Your unsaved draft is preserved. Reload the latest policy to
              review the current version before saving again.
            </span>
            <div>
              <button type="button" className="btn btn-secondary btn-small" onClick={reloadPolicy}>
                <RefreshCw size={14} aria-hidden="true" />
                Reload latest policy
              </button>
            </div>
          </div>
        </div>
      ) : null}

      {saveError ? (
        <div className="banner banner-blocked" role="alert">
          <TriangleExclamationPoint size={16} aria-hidden="true" />
          <div className="banner-body">
            <strong>Policy update rejected</strong>
            <span className="break-anywhere">{saveError}</span>
            {saveErrorMeta.code ? (
              <span className="small muted">
                Code: <span className="mono">{saveErrorMeta.code}</span>
                {saveErrorMeta.correlationId ? (
                  <>
                    {" "}
                    · Correlation: <span className="mono">{saveErrorMeta.correlationId}</span>
                  </>
                ) : null}
              </span>
            ) : null}
            <span className="small muted">Draft values were preserved for correction.</span>
          </div>
        </div>
      ) : null}

      <form className="page-section" onSubmit={(event) => void handleSubmit(event)} noValidate>
        <div className="section-heading-row">
          <h2>Guardrail thresholds</h2>
          <span className="small muted">
            {canEdit ? "Editable by tenant_admin" : "Read-only"}
          </span>
        </div>

        <fieldset className="fieldset-reset stack stack-lg" disabled={!canEdit || saving}>
          <legend className="visually-hidden">Tenant policy thresholds</legend>
          <div className="form-grid">
            <div>
              <label className="field-label" htmlFor="policy-auto-amount">
                Auto-approve max amount
              </label>
              <input
                id="policy-auto-amount"
                className="field-input field-input-mono"
                type="text"
                inputMode="decimal"
                autoComplete="off"
                value={draft.autoApproveMaxAmount}
                aria-invalid={fieldErrors.autoApproveMaxAmount ? "true" : undefined}
                aria-describedby={
                  fieldErrors.autoApproveMaxAmount
                    ? "policy-auto-amount-error"
                    : "policy-auto-amount-hint"
                }
                onChange={(event) => updateDraft("autoApproveMaxAmount", event.target.value)}
              />
              <p id="policy-auto-amount-hint" className="field-hint">
                Non-negative decimal string, at most four decimal places, less than 10^14.
              </p>
              {fieldErrors.autoApproveMaxAmount ? (
                <p id="policy-auto-amount-error" className="field-error">
                  <TriangleExclamationPoint size={12} aria-hidden="true" />
                  {fieldErrors.autoApproveMaxAmount}
                </p>
              ) : null}
            </div>

            <div>
              <label className="field-label" htmlFor="policy-auto-pct">
                Auto-approve max percentage
              </label>
              <input
                id="policy-auto-pct"
                className="field-input field-input-mono"
                type="text"
                inputMode="decimal"
                autoComplete="off"
                value={draft.autoApproveMaxPct}
                aria-invalid={fieldErrors.autoApproveMaxPct ? "true" : undefined}
                aria-describedby={
                  fieldErrors.autoApproveMaxPct
                    ? "policy-auto-pct-error"
                    : "policy-auto-pct-hint"
                }
                onChange={(event) => updateDraft("autoApproveMaxPct", event.target.value)}
              />
              <p id="policy-auto-pct-hint" className="field-hint">
                Non-negative percentage decimal string (for example 2.0000), at most four decimal
                places, less than 1000.
              </p>
              {fieldErrors.autoApproveMaxPct ? (
                <p id="policy-auto-pct-error" className="field-error">
                  <TriangleExclamationPoint size={12} aria-hidden="true" />
                  {fieldErrors.autoApproveMaxPct}
                </p>
              ) : null}
            </div>

            <div>
              <label className="field-label" htmlFor="policy-dual-threshold">
                Dual-approval threshold amount
              </label>
              <input
                id="policy-dual-threshold"
                className="field-input field-input-mono"
                type="text"
                inputMode="decimal"
                autoComplete="off"
                value={draft.dualApprovalThresholdAmount}
                aria-invalid={fieldErrors.dualApprovalThresholdAmount ? "true" : undefined}
                aria-describedby={
                  fieldErrors.dualApprovalThresholdAmount
                    ? "policy-dual-threshold-error"
                    : "policy-dual-threshold-hint"
                }
                onChange={(event) =>
                  updateDraft("dualApprovalThresholdAmount", event.target.value)
                }
              />
              <p id="policy-dual-threshold-hint" className="field-hint">
                Non-negative decimal string, at most four decimal places, less than 10^14. Cases at
                or above this amount require two approvals.
              </p>
              {fieldErrors.dualApprovalThresholdAmount ? (
                <p id="policy-dual-threshold-error" className="field-error">
                  <TriangleExclamationPoint size={12} aria-hidden="true" />
                  {fieldErrors.dualApprovalThresholdAmount}
                </p>
              ) : null}
            </div>

            <div>
              <label className="field-label" htmlFor="policy-threshold-mode">
                Threshold combination mode
              </label>
              <select
                id="policy-threshold-mode"
                className="field-input"
                value={draft.thresholdMode}
                onChange={(event) =>
                  updateDraft("thresholdMode", event.target.value as ThresholdCombinationMode)
                }
              >
                <option value="AND">AND — amount and percentage thresholds both apply</option>
                <option value="OR">OR — either threshold may satisfy auto-approval</option>
              </select>
              <p className="field-hint">
                Server-evaluated combination rule. Bounds are inclusive on the server.
              </p>
            </div>
          </div>
        </fieldset>

        <div className="page-section" style={{ padding: 12 }}>
          <div className="section-heading-row">
            <h2 id="policy-locked-rules-heading">Locked server rules</h2>
            <span className="badge badge-muted">
              <Lock size={14} aria-hidden="true" />
              Read-only
            </span>
          </div>
          <dl className="readonly-rules" aria-labelledby="policy-locked-rules-heading">
            <dt className="mono">inclusive_bounds</dt>
            <dd className="mono">{String(policy.inclusive_bounds)}</dd>
            <dt className="mono">required_approvals_high_value</dt>
            <dd className="mono">{policy.required_approvals_high_value}</dd>
            <dt className="mono">eligible_approver_roles</dt>
            <dd className="mono">{JSON.stringify(policy.eligible_approver_roles)}</dd>
            <dt className="mono">paused_cases_reevaluation</dt>
            <dd className="mono">{policy.paused_cases_reevaluation}</dd>
          </dl>
          <p className="small muted">
            Locked server rules are displayed exactly as supplied and are always sent unchanged.
            inclusive_bounds: true, required_approvals_high_value: 2, eligible_approver_roles:
            [&quot;finance_approver&quot;]. Policy updates never silently resume paused cases;
            paused cases re-evaluate on resume only.
          </p>
        </div>

        <div className="row">
          {canEdit ? (
            <>
              <button
                type="submit"
                className="btn"
                disabled={saving || !dirty}
              >
                {saving ? "Saving policy..." : "Save policy"}
              </button>
              <button
                type="button"
                className="btn btn-quiet"
                onClick={resetDraft}
                disabled={saving || !dirty}
              >
                <RotateCcw size={14} aria-hidden="true" />
                Reset draft
              </button>
              {dirty ? <span className="small tone-review">Unsaved changes</span> : null}
            </>
          ) : (
            <span className="decision-lock">
              <Lock size={14} aria-hidden="true" className="tone-blocked" />
              <span>Locked: Editing requires tenant_admin</span>
            </span>
          )}
        </div>
        {canEdit ? (
          <p className="small muted">
            Saving sends expected_version v{policy.version} with the locked server rules. Unsaved
            changes are never saved silently on navigation or tenant switch.
          </p>
        ) : null}
      </form>
    </div>
  );
}
