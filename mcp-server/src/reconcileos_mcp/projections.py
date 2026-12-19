"""Exact allowlist projections from pinned upstream shapes to minimized outputs."""

from __future__ import annotations

import json
import re
from typing import Any

from .contract import Contract
from .errors import ToolFailure

_BACKEND_SPACE_TIMESTAMP = re.compile(
    r"^(?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2}) "
    r"(?P<time>[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2}))$"
)


def reject_constant(value: str) -> Any:
    raise ValueError(f"unsupported JSON constant: {value}")


def parse_json_body(body: bytes) -> Any:
    try:
        text = body.decode("utf-8")
        return json.loads(text, parse_constant=reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ToolFailure("INVALID_UPSTREAM_RESPONSE") from exc


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def compact_bytes(value: Any) -> int:
    return len(compact_json(value).encode("utf-8"))


def require_mapping(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ToolFailure("INVALID_UPSTREAM_RESPONSE")
    return value


def require_key(obj: dict[str, Any], key: str, context: str) -> Any:
    if key not in obj:
        raise ToolFailure("INVALID_UPSTREAM_RESPONSE")
    return obj[key]


def require_list(obj: dict[str, Any], key: str, context: str) -> list[Any]:
    value = require_key(obj, key, context)
    if not isinstance(value, list):
        raise ToolFailure("INVALID_UPSTREAM_RESPONSE")
    return value


def _validate_projection(contract: Contract, schema_name: str, output: Any, tool: str) -> None:
    tool_spec = contract.tools[tool]
    if not contract.validate(schema_name, output):
        raise ToolFailure("INVALID_UPSTREAM_RESPONSE")
    if compact_bytes(output) > tool_spec.max_output_bytes:
        raise ToolFailure("OUTPUT_LIMIT_EXCEEDED")


def project_list_cases(
    contract: Contract, arguments: dict[str, Any], upstream: Any
) -> dict[str, Any]:
    data = require_mapping(upstream, "CaseListResponse")
    page = require_key(data, "page", "CaseListResponse")
    total = require_key(data, "total", "CaseListResponse")
    items = require_list(data, "items", "CaseListResponse")
    tool = contract.tools["list_cases"]
    page_size = arguments.get("page_size", tool.page_size_default or 20)
    if not isinstance(page_size, int) or isinstance(page_size, bool):
        raise ToolFailure("INVALID_ARGUMENTS")
    if len(items) > page_size or len(items) > 20:
        raise ToolFailure("INVALID_UPSTREAM_RESPONSE")
    projected_items: list[dict[str, Any]] = []
    for index, raw_item in enumerate(items):
        item = require_mapping(raw_item, f"items[{index}]")
        projected_items.append(
            {
                "case_id": require_key(item, "id", f"items[{index}]"),
                "status": require_key(item, "status", f"items[{index}]"),
                "currency": require_key(item, "currency", f"items[{index}]"),
                "invoice_total": require_key(item, "invoice_total", f"items[{index}]"),
                "matched_payable_total": require_key(
                    item, "matched_payable_total", f"items[{index}]"
                ),
                "variance_amount": require_key(item, "variance_amount", f"items[{index}]"),
            }
        )
    output = {"page": page, "total": total, "items": projected_items}
    _validate_projection(contract, tool.output_schema_name, output, "list_cases")
    return output


def project_case_summary(contract: Contract, upstream: Any) -> dict[str, Any]:
    data = require_mapping(upstream, "CaseDetailResponse")
    summary = require_mapping(
        require_key(data, "case_summary", "CaseDetailResponse"), "case_summary"
    )
    raw_lines = require_list(data, "ledger_lines", "CaseDetailResponse")
    raw_citations = require_list(data, "contract_citations", "CaseDetailResponse")
    if len(raw_lines) > 200 or len(raw_citations) > 50:
        raise ToolFailure("INVALID_UPSTREAM_RESPONSE")
    lines: list[dict[str, Any]] = []
    for index, raw_line in enumerate(raw_lines):
        line = require_mapping(raw_line, f"ledger_lines[{index}]")
        lines.append(
            {
                key: require_key(line, key, f"ledger_lines[{index}]")
                for key in (
                    "line_id",
                    "evidence_status",
                    "verdict",
                    "amount_delta",
                    "received_qty_delta",
                    "unit_price_pct_delta",
                    "linked_clause_id",
                )
            }
        )
    citations: list[dict[str, Any]] = []
    for index, raw_citation in enumerate(raw_citations):
        citation = require_mapping(raw_citation, f"contract_citations[{index}]")
        citations.append(
            {
                key: require_key(citation, key, f"contract_citations[{index}]")
                for key in ("clause_id", "page_number")
            }
        )
    output = {
        "status": require_key(summary, "status", "case_summary"),
        "currency": require_key(summary, "currency", "case_summary"),
        "matched_payable_total": require_key(summary, "matched_payable_total", "case_summary"),
        "line_differences": lines,
        "citation_identifiers": citations,
    }
    tool = contract.tools["get_case_summary"]
    _validate_projection(contract, tool.output_schema_name, output, "get_case_summary")
    return output


def _normalize_audit_timestamp(created_at: str) -> str:
    match = _BACKEND_SPACE_TIMESTAMP.fullmatch(created_at)
    if match is None:
        return created_at
    return f"{match.group('date')}T{match.group('time')}"


def project_audit_summary(contract: Contract, upstream: Any) -> dict[str, Any]:
    data = require_mapping(upstream, "CaseAuditResponse")
    raw_events = require_list(data, "audit_events", "CaseAuditResponse")
    normalized: list[dict[str, Any]] = []
    for index, raw_event in enumerate(raw_events):
        event = require_mapping(raw_event, f"audit_events[{index}]")
        action = require_key(event, "action", f"audit_events[{index}]")
        created_at = require_key(event, "created_at", f"audit_events[{index}]")
        if not isinstance(action, str) or not isinstance(created_at, str):
            raise ToolFailure("INVALID_UPSTREAM_RESPONSE")
        normalized.append(
            {
                "event_kind": action,
                "occurred_at": _normalize_audit_timestamp(created_at),
            }
        )
    output = {
        "events": normalized[:20],
        "truncated": len(normalized) > 20,
    }
    tool = contract.tools["get_audit_summary"]
    _validate_projection(contract, tool.output_schema_name, output, "get_audit_summary")
    return output
