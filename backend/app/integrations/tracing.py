"""Optional hosted tracing and always-available local timeline records."""

import os
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from langsmith import Client, tracing_context

from app.config import Settings, get_settings

_trace_client: Client | None = None
_trace_project: str | None = None


def _scrub_trace_ops(ops: Sequence[dict[str, Any]]) -> Sequence[dict[str, Any]]:
    # Preserve only structural identifiers and timing; all free-form fields are omitted.
    allowed = {"id", "trace_id", "parent_run_id", "dotted_order", "start_time", "end_time", "run_type", "session_id", "session_name", "status"}
    return [{**{key: value for key, value in op.items() if key in allowed},
             **({"name": "reconciliation"} if "name" in op else {}),
             **({"inputs": {"redacted": True}} if "inputs" in op else {}),
             **({"outputs": {"redacted": True}} if "outputs" in op else {}),
             **({"error": "[REDACTED]"} if op.get("error") else {})} for op in ops]


def graph_trace_context() -> Any:
    return tracing_context(enabled=_trace_client is not None, client=_trace_client, project_name=_trace_project)


def configure_langsmith_env(settings: Settings | None = None) -> bool:
    global _trace_client, _trace_project
    settings = settings or get_settings()
    enabled = (settings.langsmith_tracing or settings.langchain_tracing_v2) and bool(settings.langsmith_api_key.strip())
    # Only explicit, masked graph contexts may trace; never enable global SDK tracing.
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    os.environ["LANGSMITH_TRACING"] = "false"
    _trace_client = Client(api_key=settings.langsmith_api_key, hide_inputs=True, hide_outputs=True,
                           hide_metadata=True, anonymizer=lambda values: {key: "[REDACTED]" for key in values},
                           process_buffered_run_ops=_scrub_trace_ops, run_ops_buffer_size=1,
                           omit_traced_runtime_info=True) if enabled else None
    _trace_project = settings.langsmith_project if enabled else None
    if enabled:
        os.environ["LANGSMITH_API_KEY"] = settings.langsmith_api_key
        os.environ["LANGSMITH_PROJECT"] = settings.langsmith_project
    return enabled


def build_timeline_event(
    *,
    cursor_seq: int,
    node_name: str,
    state: str,
    attempt: int = 1,
    duration_ms: float = 0.0,
    verdict: str = "",
    reason: str = "",
    provider: str = "deterministic",
    trace_id: str | None = None,
    trace_url: str | None = None,
    interrupt_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "cursor_seq": cursor_seq,
        "node_name": node_name,
        "state": state,
        "attempt": attempt,
        "started_at": datetime.now(UTC).isoformat(),
        "duration_ms": duration_ms,
        "verdict": verdict,
        "reason": reason,
        "provider": provider,
        "trace_id": trace_id,
        "trace_url": trace_url,
        "interrupt_payload": interrupt_payload,
    }
