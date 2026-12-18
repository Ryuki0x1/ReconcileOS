import type {
  ApiErrorBody,
  CaseAuditResponse,
  CaseDecisionRequest,
  CaseDecisionResponse,
  CaseDetailResponse,
  CaseListQuery,
  CaseListResponse,
  DemoDirectoryResponse,
  DemoTokenRequest,
  DemoTokenResponse,
  EvalScorecard,
  MeResponse,
  PolicyUpdate,
  ScenarioId,
  SimulatorRunResponse,
  TenantPolicy,
} from "./types";

const configuredBaseUrl = import.meta.env.VITE_API_BASE_URL;

export const API_BASE_URL =
  typeof configuredBaseUrl === "string" && configuredBaseUrl.trim() !== ""
    ? configuredBaseUrl
    : "http://localhost:8000";

export type ApiErrorKind = "http" | "timeout" | "network";

export class ApiError extends Error {
  readonly status: number;
  readonly body: ApiErrorBody;
  readonly kind: ApiErrorKind;

  constructor(status: number, body: ApiErrorBody, kind: ApiErrorKind = "http") {
    super(body.message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
    this.kind = kind;
  }
}

export class RequestAbortedError extends Error {
  constructor() {
    super("Request aborted");
    this.name = "RequestAbortedError";
  }
}

export function isApiError(error: unknown): error is ApiError {
  return error instanceof ApiError;
}

export function isRequestAborted(error: unknown): boolean {
  return error instanceof RequestAbortedError || error instanceof DOMException && error.name === "AbortError";
}

interface RequestOptions {
  method?: "GET" | "POST" | "PUT";
  token?: string;
  body?: unknown;
  idempotencyKey?: string;
  signal?: AbortSignal;
  timeoutMs?: number;
  onUnauthorized?: () => void;
}

function emptyBody(errorCode: string, message: string, correlationId: string): ApiErrorBody {
  return {
    error_code: errorCode,
    message,
    detail: null,
    correlation_id: correlationId,
  };
}

function normalizeErrorBody(raw: unknown, status: number, correlationId: string): ApiErrorBody {
  if (raw && typeof raw === "object") {
    const candidate = raw as Record<string, unknown>;
    if (typeof candidate.error_code === "string" && typeof candidate.message === "string") {
      return {
        error_code: candidate.error_code,
        message: candidate.message,
        detail: candidate.detail ?? null,
        correlation_id:
          typeof candidate.correlation_id === "string" && candidate.correlation_id !== ""
            ? candidate.correlation_id
            : correlationId,
      };
    }
  }
  return emptyBody(`HTTP_${status}`, `Request failed with status ${status}`, correlationId);
}

async function requestJson<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const {
    method = "GET",
    token,
    body,
    idempotencyKey,
    signal,
    timeoutMs = 30000,
    onUnauthorized,
  } = options;

  const controller = new AbortController();
  let timedOut = false;
  let externallyAborted = signal?.aborted === true;

  const abortFromCaller = () => {
    externallyAborted = true;
    controller.abort();
  };
  if (signal) {
    if (signal.aborted) {
      abortFromCaller();
    } else {
      signal.addEventListener("abort", abortFromCaller, { once: true });
    }
  }

  const timer =
    timeoutMs > 0
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : undefined;

  const headers = new Headers();
  headers.set("Accept", "application/json");
  if (body !== undefined) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (idempotencyKey) {
    headers.set("X-Idempotency-Key", idempotencyKey);
  }

  const base = API_BASE_URL.replace(/\/+$/, "");

  const abortFailure = (stage: "request" | "body", correlationId = ""): Error | null => {
    if (externallyAborted || signal?.aborted === true) {
      return new RequestAbortedError();
    }
    if (timedOut) {
      return new ApiError(
        0,
        emptyBody(
          "CLIENT_TIMEOUT",
          stage === "body"
            ? "Request timed out while receiving the response body"
            : "Request timed out before a response was received",
          stage === "body" ? correlationId : "",
        ),
        "timeout",
      );
    }
    if (controller.signal.aborted) {
      return new RequestAbortedError();
    }
    return null;
  };

  try {
    const preFetchFailure = abortFailure("request");
    if (preFetchFailure) {
      throw preFetchFailure;
    }

    let response: Response;
    try {
      response = await fetch(`${base}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: controller.signal,
      });
    } catch {
      const failure = abortFailure("request");
      if (failure) {
        throw failure;
      }
      throw new ApiError(
        0,
        emptyBody("NETWORK_ERROR", "Network request failed before a response was received", ""),
        "network",
      );
    }

    const correlationId = response.headers.get("X-Correlation-ID") ?? "";

    const preReadFailure = abortFailure("body", correlationId);
    if (preReadFailure) {
      throw preReadFailure;
    }

    let text: string;
    try {
      text = await response.text();
    } catch {
      const failure = abortFailure("body", correlationId);
      if (failure) {
        throw failure;
      }
      throw new ApiError(
        0,
        emptyBody(
          "NETWORK_ERROR",
          "Network request failed while receiving the response body",
          correlationId,
        ),
        "network",
      );
    }

    const postReadFailure = abortFailure("body", correlationId);
    if (postReadFailure) {
      throw postReadFailure;
    }

    let rawBody: unknown = null;
    if (text !== "") {
      try {
        rawBody = JSON.parse(text) as unknown;
      } catch {
        rawBody = null;
      }
    }

    if (!response.ok) {
      const errorBody = normalizeErrorBody(rawBody, response.status, correlationId);
      if (response.status === 401) {
        const unauthorizedFailure = abortFailure("body", correlationId);
        if (unauthorizedFailure) {
          throw unauthorizedFailure;
        }
        onUnauthorized?.();
      }
      throw new ApiError(response.status, errorBody, "http");
    }

    if (rawBody === null) {
      throw new ApiError(
        response.status,
        emptyBody("INVALID_RESPONSE", "Server returned an empty or non-JSON response", correlationId),
        "http",
      );
    }
    return rawBody as T;
  } finally {
    if (timer !== undefined) {
      clearTimeout(timer);
    }
    if (signal) {
      signal.removeEventListener("abort", abortFromCaller);
    }
  }
}

function buildCasesQuery(query: CaseListQuery): string {
  const params = new URLSearchParams();
  for (const status of query.status ?? []) {
    params.append("status", status);
  }
  if (query.min_variance) {
    params.set("min_variance", query.min_variance);
  }
  if (query.max_variance) {
    params.set("max_variance", query.max_variance);
  }
  if (query.currency) {
    params.set("currency", query.currency);
  }
  params.set("sla_filter", query.sla_filter ?? "all");
  if (query.injection_only) {
    params.set("injection_only", "true");
  }
  params.set("sort", query.sort ?? "sla_asc");
  params.set("page", String(query.page ?? 1));
  params.set("page_size", String(query.page_size ?? 20));
  return params.toString();
}

export async function fetchDemoDirectory(signal?: AbortSignal): Promise<DemoDirectoryResponse> {
  return requestJson<DemoDirectoryResponse>("/api/v1/auth/demo-directory", {
    signal,
    timeoutMs: 15000,
  });
}

export async function requestDemoToken(
  body: DemoTokenRequest,
  signal?: AbortSignal,
): Promise<DemoTokenResponse> {
  return requestJson<DemoTokenResponse>("/api/v1/auth/demo-token", {
    method: "POST",
    body,
    signal,
    timeoutMs: 20000,
  });
}

export interface ApiClient {
  getMe(options?: { signal?: AbortSignal }): Promise<MeResponse>;
  listCases(query: CaseListQuery, options?: { signal?: AbortSignal }): Promise<CaseListResponse>;
  getCase(caseId: string, options?: { signal?: AbortSignal }): Promise<CaseDetailResponse>;
  submitDecision(
    caseId: string,
    request: CaseDecisionRequest,
    idempotencyKey: string,
    options?: { signal?: AbortSignal },
  ): Promise<CaseDecisionResponse>;
  getCaseAudit(caseId: string, options?: { signal?: AbortSignal }): Promise<CaseAuditResponse>;
  getPolicy(options?: { signal?: AbortSignal }): Promise<TenantPolicy>;
  updatePolicy(request: PolicyUpdate, options?: { signal?: AbortSignal }): Promise<TenantPolicy>;
  getEvalScorecard(options?: { signal?: AbortSignal }): Promise<EvalScorecard>;
  runEvals(options?: { signal?: AbortSignal }): Promise<EvalScorecard>;
  runSimulator(
    scenarioId: ScenarioId,
    idempotencyKey: string,
    options?: { signal?: AbortSignal },
  ): Promise<SimulatorRunResponse>;
}

export function createApiClient(
  token: string,
  onUnauthorized?: () => void,
): ApiClient {
  return {
    getMe: (options) =>
      requestJson<MeResponse>("/api/v1/auth/me", {
        token,
        onUnauthorized,
        signal: options?.signal,
      }),
    listCases: (query, options) =>
      requestJson<CaseListResponse>(`/api/v1/cases?${buildCasesQuery(query)}`, {
        token,
        onUnauthorized,
        signal: options?.signal,
      }),
    getCase: (caseId, options) =>
      requestJson<CaseDetailResponse>(`/api/v1/cases/${encodeURIComponent(caseId)}`, {
        token,
        onUnauthorized,
        signal: options?.signal,
      }),
    submitDecision: (caseId, request, idempotencyKey, options) =>
      requestJson<CaseDecisionResponse>(
        `/api/v1/cases/${encodeURIComponent(caseId)}/decisions`,
        {
          method: "POST",
          token,
          body: request,
          idempotencyKey,
          signal: options?.signal,
          timeoutMs: 60000,
          onUnauthorized,
        },
      ),
    getCaseAudit: (caseId, options) =>
      requestJson<CaseAuditResponse>(
        `/api/v1/cases/${encodeURIComponent(caseId)}/audit`,
        {
          token,
          onUnauthorized,
          signal: options?.signal,
        },
      ),
    getPolicy: (options) =>
      requestJson<TenantPolicy>("/api/v1/policy", {
        token,
        onUnauthorized,
        signal: options?.signal,
      }),
    updatePolicy: (request, options) =>
      requestJson<TenantPolicy>("/api/v1/policy", {
        method: "PUT",
        token,
        body: request,
        signal: options?.signal,
        onUnauthorized,
      }),
    getEvalScorecard: (options) =>
      requestJson<EvalScorecard>("/api/v1/evals/scorecard", {
        token,
        onUnauthorized,
        signal: options?.signal,
      }),
    runEvals: (options) =>
      requestJson<EvalScorecard>("/api/v1/evals/run", {
        method: "POST",
        token,
        signal: options?.signal,
        timeoutMs: 120000,
        onUnauthorized,
      }),
    runSimulator: (scenarioId, idempotencyKey, options) =>
      requestJson<SimulatorRunResponse>("/api/v1/simulator/run", {
        method: "POST",
        token,
        body: { scenario_id: scenarioId },
        idempotencyKey,
        signal: options?.signal,
        timeoutMs: 120000,
        onUnauthorized,
      }),
  };
}
