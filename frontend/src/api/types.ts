/** Typed HTTP contracts mirroring backend/app/api and backend/app/services. */

export type Role = "analyst" | "finance_approver" | "tenant_admin" | "auditor";

export type TenantSlug = "acme-industrial" | "northstar-medtech";

export type CaseStatus =
  | "HITL_PAUSED"
  | "AUTO_APPROVED"
  | "APPROVED_POSTED"
  | "POLICY_BLOCKED"
  | "ESCALATED"
  | "RESOLVED_SHORT_PAY"
  | "RESOLVED_CREDIT_MEMO";

export type InjectionStatus = "CLEAN" | "QUARANTINED" | "SCAN_UNAVAILABLE";

export type ScenarioId =
  | "clean_3way_auto_approve"
  | "contract_tier_price_variance"
  | "partial_delivery_short_pay"
  | "duplicate_webhook_replay"
  | "flaky_erp_503_schema_drift"
  | "prompt_injection_dispute_email";

export type EvidenceStatus =
  | "MATCHED"
  | "VARIANCE"
  | "MISSING_EVIDENCE"
  | "NOT_APPLICABLE";

export type DecisionType =
  | "APPROVE_POST"
  | "SHORT_PAY"
  | "REQUEST_CREDIT_MEMO"
  | "ESCALATE";

export type DecisionOutcome =
  | "POSTED_TO_ERP"
  | "AWAITING_SECOND_APPROVER"
  | "CREDIT_MEMO_REQUESTED"
  | "ESCALATED"
  | "REPLAY_IGNORED";

export type IdempotencyChainOutcome = "ACCEPTED" | "REPLAY_IGNORED";

export type IdempotencyOutcome =
  | "IN_FLIGHT"
  | "ACCEPTED"
  | "REPLAY_IGNORED"
  | "FAILED"
  | "UNKNOWN";

export type ThresholdCombinationMode = "AND" | "OR";

export type EvalStatus =
  | "NOT_VERIFIED"
  | "PASS"
  | "FAIL"
  | "STALE"
  | "IN_PROGRESS";

export type EvalRunType = "GOLDEN_EVAL" | "RLS_VERIFICATION";

export interface TenantInfo {
  id: string;
  slug: string;
  short_code: string;
  name: string;
}

export interface DemoDirectoryResponse {
  tenants: TenantInfo[];
  roles: Role[];
}

export interface DemoTokenRequest {
  tenant_slug: TenantSlug;
  role: Role;
  actor_suffix?: string | null;
}

export interface ActorInfo {
  sub: string;
  role: Role;
}

export interface CapabilitySet {
  read_evidence: boolean;
  read_audit: boolean;
  escalate: boolean;
  approve_post: boolean;
  short_pay: boolean;
  request_credit_memo: boolean;
  edit_tenant_policy: boolean;
  reveal_redacted_span: boolean;
  run_simulator: boolean;
  run_evals: boolean;
  read_scorecard: boolean;
}

export interface DemoTokenResponse {
  access_token: string;
  token_type: "bearer";
  expires_at: string;
  tenant: TenantInfo;
  actor: ActorInfo;
  capabilities: CapabilitySet;
  lock_reasons: Record<string, string>;
}

export interface MeResponse {
  actor: ActorInfo;
  tenant: TenantInfo;
  capabilities: CapabilitySet;
  lock_reasons: Record<string, string>;
}

export interface ApprovalRecordResponse {
  actor_sub: string;
  case_id: string;
  checkpoint_version: number;
  policy_version: number;
  decision: string;
  currency: string;
  payable_amount: string | null;
  credit_memo_amount: string | null;
}

export interface CaseSummaryResponse {
  id: string;
  external_invoice_id: string;
  vendor_name: string;
  po_number: string | null;
  currency: string;
  invoice_total: string;
  matched_payable_total: string | null;
  variance_amount: string | null;
  variance_pct: string | null;
  variance_basis: string;
  status: CaseStatus;
  pause_reason: string | null;
  policy_version: number;
  evaluated_policy_version: number;
  checkpoint_version: number;
  sla_deadline_at: string | null;
  approvals_received: ApprovalRecordResponse[];
  required_approvals: number;
  injection_status: InjectionStatus;
  erp_posting_id: string | null;
  synthetic_demo_data: boolean;
  llm_provider: "mock" | "azure";
  llm_proposal: Record<string, unknown> | null;
  created_at: string;
  updated_at: string;
}

export interface LedgerLineResponse {
  line_id: string;
  sku: string;
  description: string | null;
  unit: string | null;
  invoice_qty: string;
  invoice_unit_price: string;
  invoice_amount: string;
  po_qty: string | null;
  po_unit_price: string | null;
  po_amount: string | null;
  receipt_qty: string | null;
  receipt_amount: string | null;
  unit_price_pct_delta: string | null;
  amount_delta: string | null;
  received_qty_delta: string | null;
  evidence_status: EvidenceStatus;
  verdict: string;
  linked_clause_id: string | null;
}

export interface ContractCitationResponse {
  contract_title: string;
  contract_version: string;
  tenant_id: string;
  vendor_name: string | null;
  section: string;
  clause_id: string;
  page_number: number;
  char_start: number;
  char_end: number;
  quoted_span: string;
  similarity_score: string;
  retrieved_at: string;
}

export interface DisputeEmailResponse {
  message_id: string;
  sender: string;
  received_at: string;
  subject: string;
  untrusted_label: "Untrusted vendor text";
  injection_status: InjectionStatus;
  detector_reason: string | null;
  scanned_at: string | null;
  sanitized_excerpt: string;
  full_plain_text_redacted: string;
  raw_span_reveal_allowed: boolean;
  redacted_spans: string[];
}

export interface InterruptPayload {
  required_role?: string;
  checkpoint_ref?: string;
  policy_reason?: string;
  policy_version?: number;
  [key: string]: unknown;
}

export interface ErpAttempt {
  operation: string;
  attempt: number;
  status_code: number | null;
  schema_version: string | null;
  schema_normalized: boolean;
  duration_ms: number;
  detail: string;
}

export interface TimelineEventResponse {
  cursor_seq: number;
  node_name: string;
  state: string;
  attempt: number;
  started_at: string;
  duration_ms: number;
  verdict: string;
  reason: string;
  provider: string;
  trace_id: string | null;
  trace_url: string | null;
  interrupt_payload: InterruptPayload | null;
  erp_attempts: ErpAttempt[] | null;
}

export interface ProviderInputScanResponse {
  phase: "provider_context" | "provider_message";
  reasons: string[];
}

export interface CaseListResponse {
  tenant: TenantInfo;
  tenant_id: string;
  tenant_short_code: string;
  actor_role: Role;
  items: CaseSummaryResponse[];
  total: number;
  page: number;
  page_size: number;
  capabilities: CapabilitySet;
}

export interface CaseListQuery {
  status?: CaseStatus[];
  min_variance?: string | null;
  max_variance?: string | null;
  currency?: string | null;
  sla_filter?: "all" | "overdue" | "due_soon";
  injection_only?: boolean;
  sort?: "sla_asc" | "variance_desc" | "updated_desc";
  page?: number;
  page_size?: number;
}

export interface CaseDetailResponse {
  tenant_id: string;
  tenant_short_code: string;
  actor_role: Role;
  case_summary: CaseSummaryResponse;
  ledger_lines: LedgerLineResponse[];
  provider_input_scan: ProviderInputScanResponse | null;
  contract_citations: ContractCitationResponse[];
  dispute_email: DisputeEmailResponse | null;
  timeline_events: TimelineEventResponse[];
  allowed_actions: CapabilitySet;
  lock_reasons: Record<string, string>;
}

export interface CaseDecisionRequest {
  decision: DecisionType;
  note: string;
  expected_checkpoint_version: number;
  expected_policy_version: number;
  short_pay_amount: string | null;
  credit_memo_amount: string | null;
  escalation_target: string | null;
}

export interface CaseDecisionResponse {
  tenant_id: string;
  tenant_short_code: string;
  actor_role: Role;
  case_id: string;
  status: CaseStatus;
  decision_outcome: DecisionOutcome;
  idempotency_outcome: IdempotencyChainOutcome;
  idempotency_key: string;
  erp_posting_id: string | null;
  approvals_received: ApprovalRecordResponse[];
  required_approvals: number;
  audit_event_id: string;
}

export interface AuditEventResponse {
  seq_id: number;
  event_id: string;
  tenant_id: string;
  case_id: string | null;
  actor_sub: string;
  actor_role: string;
  action: string;
  reason: string;
  before_state: Record<string, unknown> | null;
  after_state: Record<string, unknown> | null;
  policy_version: number | null;
  checkpoint_ref: string | null;
  idempotency_key: string | null;
  erp_posting_id: string | null;
  prev_hash: string;
  event_hash: string;
  created_at: string;
}

export interface IdempotencyRecordResponse {
  id: string;
  tenant_id: string;
  scope: string;
  idempotency_key: string;
  request_hash: string;
  outcome: IdempotencyOutcome;
  attempt_generation: number;
  erp_posting_id: string | null;
  response_json: Record<string, unknown> | null;
  created_at: string;
  updated_at: string;
}

export interface CaseAuditResponse {
  tenant_id: string;
  tenant_short_code: string;
  actor_role: Role;
  audit_events: AuditEventResponse[];
  idempotency_records: IdempotencyRecordResponse[];
}

export interface SimulatorRunRequest {
  scenario_id: ScenarioId;
}

export interface SimulatorRunResponse {
  run_id: string;
  scenario_id: ScenarioId;
  synthetic_demo_data: true;
  case_id: string;
  final_status: CaseStatus;
  idempotency_outcome: IdempotencyChainOutcome;
  erp_retry_count: number;
  audit_event_id: string;
  tenant_id: string;
  tenant_short_code: string;
  actor_role: Role;
}

export interface TenantPolicy {
  id: string;
  tenant_id: string;
  version: number;
  auto_approve_max_amount: string;
  auto_approve_max_pct: string;
  threshold_combination_mode: ThresholdCombinationMode;
  inclusive_bounds: boolean;
  dual_approval_threshold_amount: string;
  required_approvals_high_value: number;
  eligible_approver_roles: string[];
  paused_cases_reevaluation: "on_resume_only";
  updated_by: string;
  updated_at: string;
}

export interface PolicyUpdate {
  expected_version: number;
  auto_approve_max_amount: string;
  auto_approve_max_pct: string;
  threshold_combination_mode: ThresholdCombinationMode;
  inclusive_bounds: true;
  dual_approval_threshold_amount: string;
  required_approvals_high_value: 2;
  eligible_approver_roles: ["finance_approver"];
}

export interface EvalRunSummary {
  run_id: string;
  run_type: EvalRunType;
  status: EvalStatus;
  provider: string;
  code_revision: string;
  policy_version: number;
  dataset_version: string;
  suite_kind: string | null;
  fixture_policy_snapshot: Record<string, unknown> | null;
  passed: number;
  total: number;
  unsafe_eligible_cases: number;
  false_approvals: number;
  target_false_approval_rate: "0.00%";
  completed_at: string;
}

export interface RLSVerification {
  status: EvalStatus;
  suite_revision: string | null;
  tested_tenants: string[];
  passed_checks: number;
  failed_checks: number;
  last_run_at: string | null;
}

export interface EvalScorecard {
  latest_golden_eval: EvalRunSummary | null;
  rls_verification: RLSVerification;
  history: EvalRunSummary[];
}

export interface ApiErrorBody {
  error_code: string;
  message: string;
  detail: unknown;
  correlation_id: string;
}
