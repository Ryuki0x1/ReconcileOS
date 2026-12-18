import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ApiClient } from "../api/client";
import { ApiError, isRequestAborted } from "../api/client";
import type {
  CaseListResponse,
  CaseStatus,
  CaseSummaryResponse,
} from "../api/types";
import { createLinkedAbort } from "../lib/abort";
import { compareDecimalStrings, isValidDecimalString } from "../lib/decimal";
import { ALL_CASE_STATUSES, apiErrorDetailText } from "../lib/format";

export type SlaFilter = "all" | "overdue" | "due_soon";
export type QueueSort = "sla_asc" | "variance_desc" | "updated_desc";

export interface QueueFilters {
  statuses: CaseStatus[];
  currency: string;
  minVariance: string;
  maxVariance: string;
  slaFilter: SlaFilter;
  injectionOnly: boolean;
  sort: QueueSort;
  page: number;
  pageSize: number;
}

const DEFAULT_FILTERS: QueueFilters = {
  statuses: [],
  currency: "",
  minVariance: "",
  maxVariance: "",
  slaFilter: "all",
  injectionOnly: false,
  sort: "sla_asc",
  page: 1,
  pageSize: 20,
};

const EMPTY_CASES: CaseSummaryResponse[] = [];

export function validateQueueFilters(filters: QueueFilters): string | null {
  let minValue: string | null = null;
  let maxValue: string | null = null;
  if (filters.minVariance !== "") {
    if (!isValidDecimalString(filters.minVariance)) {
      return "Min variance must be a valid decimal string.";
    }
    if (compareDecimalStrings(filters.minVariance, "0") < 0) {
      return "Min variance must be zero or greater.";
    }
    minValue = filters.minVariance;
  }
  if (filters.maxVariance !== "") {
    if (!isValidDecimalString(filters.maxVariance)) {
      return "Max variance must be a valid decimal string.";
    }
    if (compareDecimalStrings(filters.maxVariance, "0") < 0) {
      return "Max variance must be zero or greater.";
    }
    maxValue = filters.maxVariance;
  }
  if ((minValue !== null || maxValue !== null || filters.sort === "variance_desc") && !filters.currency) {
    return "Select a currency before comparing or sorting variance.";
  }
  if (minValue !== null && maxValue !== null && compareDecimalStrings(minValue, maxValue) > 0) {
    return "Min variance cannot exceed max variance.";
  }
  return null;
}

export interface CaseQueueState {
  filters: QueueFilters;
  data: CaseListResponse | null;
  items: CaseSummaryResponse[];
  loading: boolean;
  error: string | null;
  validationError: string | null;
  hasActiveFilters: boolean;
  setStatus(status: CaseStatus, checked: boolean): void;
  updateFilters(patch: Partial<QueueFilters>): void;
  clearFilters(): void;
  setPage(page: number): void;
  reload(): void;
}

export function useCaseQueue(
  api: ApiClient,
  contextSignal: AbortSignal,
  refreshToken: number,
  contextEpoch: number,
  isContextCurrent: (epoch: number, signal?: AbortSignal) => boolean,
): CaseQueueState {
  const [filters, setFilters] = useState<QueueFilters>(DEFAULT_FILTERS);
  const [data, setData] = useState<CaseListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const lastQueryKeyRef = useRef<string | null>(null);

  const validationError = useMemo(() => validateQueueFilters(filters), [filters]);

  const hasActiveFilters = useMemo(
    () =>
      filters.statuses.length > 0 ||
      filters.currency !== "" ||
      filters.minVariance !== "" ||
      filters.maxVariance !== "" ||
      filters.slaFilter !== "all" ||
      filters.injectionOnly ||
      filters.sort !== "sla_asc",
    [filters],
  );

  useEffect(() => {
    if (validationError) {
      lastQueryKeyRef.current = null;
      setData(null);
      setLoading(false);
      setError(null);
      return;
    }
    let active = true;
    const epoch = contextEpoch;
    const linked = createLinkedAbort(contextSignal);
    const queryKey = JSON.stringify([
      filters.statuses,
      filters.currency,
      filters.minVariance,
      filters.maxVariance,
      filters.slaFilter,
      filters.injectionOnly,
      filters.sort,
      filters.page,
      filters.pageSize,
    ]);
    const sameQuery = lastQueryKeyRef.current === queryKey;
    lastQueryKeyRef.current = queryKey;
    setLoading(true);
    setError(null);
    if (!sameQuery) {
      setData(null);
    }

    api
      .listCases(
        {
          status: filters.statuses,
          min_variance: filters.minVariance === "" ? null : filters.minVariance,
          max_variance: filters.maxVariance === "" ? null : filters.maxVariance,
          currency: filters.currency === "" ? null : filters.currency,
          sla_filter: filters.slaFilter,
          injection_only: filters.injectionOnly,
          sort: filters.sort,
          page: filters.page,
          page_size: filters.pageSize,
        },
        { signal: linked.controller.signal },
      )
      .then((response) => {
        if (!active || !isContextCurrent(epoch, linked.controller.signal)) {
          return;
        }
        setData(response);
        setLoading(false);
      })
      .catch((caught: unknown) => {
        if (!active || isRequestAborted(caught) || !isContextCurrent(epoch, linked.controller.signal)) {
          return;
        }
        setLoading(false);
        if (caught instanceof ApiError) {
          const detail = apiErrorDetailText(caught.body.detail);
          const suffix = detail ? ` ${detail}` : "";
          const correlation = caught.body.correlation_id
            ? ` (correlation ${caught.body.correlation_id})`
            : "";
          setError(`${caught.body.message}${suffix}${correlation}`);
        } else {
          setError("Unable to load the exception queue.");
        }
      });

    return () => {
      active = false;
      linked.controller.abort();
      linked.cleanup();
    };
  }, [api, contextEpoch, contextSignal, filters, validationError, refreshToken, reloadNonce, isContextCurrent]);

  const updateFilters = useCallback((patch: Partial<QueueFilters>) => {
    setFilters((previous) => ({
      ...previous,
      ...patch,
      page: patch.page !== undefined ? patch.page : 1,
    }));
  }, []);

  const setStatus = useCallback((status: CaseStatus, checked: boolean) => {
    setFilters((previous) => {
      const nextStatuses = checked
        ? ALL_CASE_STATUSES.filter(
            (candidate) => candidate === status || previous.statuses.includes(candidate),
          )
        : previous.statuses.filter((candidate) => candidate !== status);
      return { ...previous, statuses: nextStatuses, page: 1 };
    });
  }, []);

  const clearFilters = useCallback(() => {
    setFilters((previous) => ({ ...DEFAULT_FILTERS, pageSize: previous.pageSize }));
  }, []);

  const setPage = useCallback((page: number) => {
    setFilters((previous) => ({ ...previous, page: Math.max(1, page) }));
  }, []);

  const reload = useCallback(() => {
    setReloadNonce((value) => value + 1);
  }, []);

  return {
    filters,
    data,
    items: data?.items ?? EMPTY_CASES,
    loading,
    error,
    validationError,
    hasActiveFilters,
    setStatus,
    updateFilters,
    clearFilters,
    setPage,
    reload,
  };
}
