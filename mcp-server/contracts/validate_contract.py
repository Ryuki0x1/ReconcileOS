#!/usr/bin/env python3
"""Stdlib-only validator for the Phase 4 Wave 1B MCP contract fixtures.

This ships no MCP runtime and performs no network, database or filesystem writes.
It validates:
  * backend source pins (SHA-256) and schema strictness;
  * positive/negative fixtures against strict JSON Schema draft 2020-12 subsets;
  * synthetic allowed/denied scenarios, tenant binding, audit opt-in, bounds and
    output minimization/redaction using fixture projections only.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
CORRELATION_ID = "synth-cid-0001"
DRAFT = "https://json-schema.org/draft/2020-12/schema"

ANNOTATIONS = {"$schema", "$id", "title", "description", "default"}
ASSERTIONS = {
    "type",
    "enum",
    "const",
    "pattern",
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "items",
    "minItems",
    "maxItems",
    "uniqueItems",
    "properties",
    "required",
    "additionalProperties",
}
SUPPORTED_KEYWORDS = ANNOTATIONS | ASSERTIONS


class ContractFailure(AssertionError):
    pass


class UpstreamInvalid(Exception):
    pass


def fail(message: str) -> None:
    raise ContractFailure(message)


def ensure_no_errors(errors: list[str], label: str) -> None:
    if errors:
        fail(f"{label}: {errors[0]}")


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"cannot load JSON {path}: {exc}")


def compact_bytes(value: Any) -> int:
    return len(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )


def fixture_path(relative: str) -> Path:
    if not isinstance(relative, str) or not relative:
        fail(f"invalid fixture path: {relative!r}")
    path = (ROOT / relative).resolve()
    if not path.is_relative_to(ROOT):
        fail(f"fixture path escapes contracts root: {relative}")
    if not path.is_file():
        fail(f"missing fixture: {relative}")
    return path


def _type_matches(instance: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(instance, dict)
    if expected == "array":
        return isinstance(instance, list)
    if expected == "string":
        return isinstance(instance, str)
    if expected == "boolean":
        return isinstance(instance, bool)
    if expected == "null":
        return instance is None
    if expected == "integer":
        return isinstance(instance, int) and not isinstance(instance, bool)
    if expected == "number":
        return isinstance(instance, (int, float)) and not isinstance(instance, bool)
    fail(f"unsupported schema type: {expected}")


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    return type(left) is type(right) and left == right


def validate_schema(instance: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    if not isinstance(schema, dict):
        fail(f"schema at {path} is not an object")
    unknown = set(schema) - SUPPORTED_KEYWORDS
    if unknown:
        fail(f"unsupported schema keyword(s) at {path}: {sorted(unknown)}")
    errors: list[str] = []
    expected_type = schema.get("type")
    if expected_type is not None:
        types = expected_type if isinstance(expected_type, list) else [expected_type]
        for item in types:
            if item not in {
                "object",
                "array",
                "string",
                "boolean",
                "null",
                "integer",
                "number",
            }:
                fail(f"invalid schema type {item!r} at {path}")
        if not any(_type_matches(instance, item) for item in types):
            errors.append(f"{path}: expected type {expected_type}, got {type(instance).__name__}")
            return errors
    if "enum" in schema:
        if not any(_json_equal(instance, option) for option in schema["enum"]):
            errors.append(f"{path}: value not in enum")
    if "const" in schema and not _json_equal(instance, schema["const"]):
        errors.append(f"{path}: value does not equal const")
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: shorter than minLength {schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: longer than maxLength {schema['maxLength']}")
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            errors.append(f"{path}: does not match pattern {schema['pattern']}")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: above maximum {schema['maximum']}")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: fewer than minItems {schema['minItems']}")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: more than maxItems {schema['maxItems']}")
        if "uniqueItems" in schema and schema["uniqueItems"] is True:
            seen: set[str] = set()
            for item in instance:
                key = json.dumps(item, sort_keys=True, separators=(",", ":"))
                if key in seen:
                    errors.append(f"{path}: duplicate array item")
                    break
                seen.add(key)
        if "items" in schema:
            for index, item in enumerate(instance):
                errors.extend(validate_schema(item, schema["items"], f"{path}[{index}]"))
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: missing required property {key!r}")
        properties = schema.get("properties", {})
        for key, value in instance.items():
            if key in properties:
                errors.extend(validate_schema(value, properties[key], f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: additionalProperties unexpected key {key!r}")
        if isinstance(schema.get("additionalProperties"), dict):
            for key, value in instance.items():
                if key not in properties:
                    errors.extend(
                        validate_schema(
                            value, schema["additionalProperties"], f"{path}.{key}"
                        )
                    )
    return errors


def audit_schema_strictness(name: str, schema: dict[str, Any]) -> int:
    objects = 0

    def walk(node: Any, path: str) -> None:
        nonlocal objects
        if not isinstance(node, dict):
            fail(f"{name} schema node {path} is not an object")
        unknown = set(node) - SUPPORTED_KEYWORDS
        if unknown:
            fail(f"{name} schema node {path} has unsupported keywords {sorted(unknown)}")
        node_type = node.get("type")
        types = node_type if isinstance(node_type, list) else [node_type]
        if "object" in types:
            objects += 1
            if node.get("additionalProperties") is not False:
                fail(f"{name} object schema {path} must set additionalProperties=false")
        if "properties" in node:
            if not isinstance(node["properties"], dict):
                fail(f"{name} properties at {path} must be object")
            for key, child in node["properties"].items():
                walk(child, f"{path}.properties.{key}")
        if "items" in node:
            walk(node["items"], f"{path}.items")

    if schema.get("$schema") != DRAFT:
        fail(f"{name}: $schema must be {DRAFT}")
    expected_id = f"https://reconcileos.local/mcp/contracts/schemas/{name}"
    if schema.get("$id") != expected_id:
        fail(f"{name}: $id must be {expected_id}")
    walk(schema, "$")
    return objects


def find_forbidden_keys(
    value: Any, forbidden: set[str], path: str = "$"
) -> list[str]:
    hits: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            if key in forbidden:
                hits.append(f"{path}.{key}")
            hits.extend(find_forbidden_keys(child, forbidden, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            hits.extend(find_forbidden_keys(child, forbidden, f"{path}[{index}]"))
    return hits


def contains_key(value: Any, key: str) -> bool:
    if isinstance(value, dict):
        if key in value:
            return True
        return any(contains_key(child, key) for child in value.values())
    if isinstance(value, list):
        return any(contains_key(child, key) for child in value)
    return False


def contains_string(value: Any, needle: str) -> bool:
    if isinstance(value, str):
        return needle in value
    if isinstance(value, dict):
        return any(contains_string(child, needle) for child in value.values())
    if isinstance(value, list):
        return any(contains_string(child, needle) for child in value)
    return False


def require_mapping(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise UpstreamInvalid(f"{context} must be an object")
    return value


def require_key(obj: dict[str, Any], key: str, context: str) -> Any:
    if key not in obj:
        raise UpstreamInvalid(f"{context} missing required field {key!r}")
    return obj[key]


def require_list(obj: dict[str, Any], key: str, context: str) -> list[Any]:
    value = require_key(obj, key, context)
    if not isinstance(value, list):
        raise UpstreamInvalid(f"{context}.{key} must be an array")
    return value


def _validate_projected(output: Any, schema: dict[str, Any], tool: str) -> None:
    errors = validate_schema(output, schema)
    if errors:
        raise UpstreamInvalid(
            f"{tool} minimized output failed schema: {errors[0]}"
        )


def project_list_cases(output_schema: dict[str, Any], upstream: Any, args: dict[str, Any]) -> dict[str, Any]:
    data = require_mapping(upstream, "CaseListResponse")
    page = require_key(data, "page", "CaseListResponse")
    total = require_key(data, "total", "CaseListResponse")
    items = require_list(data, "items", "CaseListResponse")
    page_size = args.get("page_size", 20)
    if len(items) > page_size or len(items) > 20:
        raise UpstreamInvalid("CaseListResponse item count exceeds bounded page size")
    projected_items: list[dict[str, Any]] = []
    for index, raw_item in enumerate(items):
        item = require_mapping(raw_item, f"CaseListResponse.items[{index}]")
        projected_items.append(
            {
                "case_id": require_key(item, "id", f"items[{index}]"),
                "status": require_key(item, "status", f"items[{index}]"),
                "currency": require_key(item, "currency", f"items[{index}]"),
                "invoice_total": require_key(item, "invoice_total", f"items[{index}]"),
                "matched_payable_total": require_key(
                    item, "matched_payable_total", f"items[{index}]"
                ),
                "variance_amount": require_key(
                    item, "variance_amount", f"items[{index}]"
                ),
            }
        )
    output = {"page": page, "total": total, "items": projected_items}
    _validate_projected(output, output_schema, "list_cases")
    return output


def project_case_summary(output_schema: dict[str, Any], upstream: Any) -> dict[str, Any]:
    data = require_mapping(upstream, "CaseDetailResponse")
    summary = require_mapping(
        require_key(data, "case_summary", "CaseDetailResponse"), "case_summary"
    )
    raw_lines = require_list(data, "ledger_lines", "CaseDetailResponse")
    raw_citations = require_list(data, "contract_citations", "CaseDetailResponse")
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
        "matched_payable_total": require_key(
            summary, "matched_payable_total", "case_summary"
        ),
        "line_differences": lines,
        "citation_identifiers": citations,
    }
    _validate_projected(output, output_schema, "get_case_summary")
    return output


def project_audit_summary(output_schema: dict[str, Any], upstream: Any) -> dict[str, Any]:
    data = require_mapping(upstream, "CaseAuditResponse")
    raw_events = require_list(data, "audit_events", "CaseAuditResponse")
    normalized: list[dict[str, Any]] = []
    for index, raw_event in enumerate(raw_events):
        event = require_mapping(raw_event, f"audit_events[{index}]")
        action = require_key(event, "action", f"audit_events[{index}]")
        created_at = require_key(event, "created_at", f"audit_events[{index}]")
        if not isinstance(action, str) or not isinstance(created_at, str):
            raise UpstreamInvalid("audit_events action/created_at must be strings")
        normalized.append({"event_kind": action, "occurred_at": created_at})
    output = {
        "events": normalized[:20],
        "truncated": len(normalized) > 20,
    }
    _validate_projected(output, output_schema, "get_audit_summary")
    return output


def make_error(contract: dict[str, Any], code: str) -> dict[str, Any]:
    messages = contract["errors"]
    if code not in messages:
        fail(f"unknown contract error code: {code}")
    return {
        "error_code": code,
        "message": messages[code],
        "correlation_id": CORRELATION_ID,
    }


def _upstream_status_error(contract: dict[str, Any], status: Any) -> str | None:
    if status == 401:
        return "ACCESS_EXPIRED"
    if status == 403:
        return "ACCESS_DENIED"
    if status == 404:
        return "CASE_NOT_FOUND"
    if isinstance(status, int) and not isinstance(status, bool) and (
        status == 429 or status >= 500
    ):
        return "UPSTREAM_UNAVAILABLE"
    if status != 200:
        return "UPSTREAM_UNAVAILABLE"
    return None


def declared_response_bytes(spec: dict[str, Any], context: str) -> int | None:
    if "response_bytes" not in spec:
        return None
    response_bytes = spec["response_bytes"]
    if (
        not isinstance(response_bytes, int)
        or isinstance(response_bytes, bool)
        or response_bytes < 0
    ):
        fail(f"{context} has invalid response_bytes")
    return response_bytes


def checked_response_bytes(
    spec: dict[str, Any], body: Any, context: str
) -> int:
    declared = declared_response_bytes(spec, context)
    if declared is not None:
        return declared
    return compact_bytes(body)


def authorize_audit_case(
    upstream_spec: dict[str, Any],
    identity: dict[str, Any],
    args: dict[str, Any],
    contract: dict[str, Any],
    context: str,
) -> dict[str, Any] | None:
    """Model the pre-audit GET /cases/{case_id} authorization gate.

    The audit GET may run only after the case detail proves the same requested
    case, the verified identity tenant, and allowed_actions.read_audit === true.
    Absent, mismatched, malformed or false authorization fails closed.
    """
    case_detail_spec = upstream_spec.get("case_detail")
    if not isinstance(case_detail_spec, dict):
        return make_error(contract, "ACCESS_DENIED")
    if case_detail_spec.get("timed_out") is True:
        return make_error(contract, "UPSTREAM_TIMEOUT")
    if case_detail_spec.get("transport_error") is True:
        return make_error(contract, "UPSTREAM_UNAVAILABLE")
    status = case_detail_spec.get("http_status")
    status_error = _upstream_status_error(contract, status)
    if status_error is not None:
        return make_error(contract, status_error)
    max_response_bytes = contract["limits"]["upstream_response_bytes_max"]
    declared_bytes = declared_response_bytes(case_detail_spec, context)
    if declared_bytes is not None and declared_bytes > max_response_bytes:
        return make_error(contract, "OUTPUT_LIMIT_EXCEEDED")
    body_ref = case_detail_spec.get("body_fixture")
    if not isinstance(body_ref, str):
        return make_error(contract, "INVALID_UPSTREAM_RESPONSE")
    try:
        detail = load_json(fixture_path(body_ref))
    except ContractFailure:
        return make_error(contract, "INVALID_UPSTREAM_RESPONSE")
    if not isinstance(detail, dict):
        return make_error(contract, "INVALID_UPSTREAM_RESPONSE")
    if compact_bytes(detail) > max_response_bytes:
        return make_error(contract, "OUTPUT_LIMIT_EXCEEDED")
    response_bytes = checked_response_bytes(case_detail_spec, detail, context)
    if response_bytes > max_response_bytes:
        return make_error(contract, "OUTPUT_LIMIT_EXCEEDED")
    if detail.get("tenant_id") != identity["tenant"]["id"]:
        return make_error(contract, "ACCESS_DENIED")
    summary = detail.get("case_summary")
    if not isinstance(summary, dict) or summary.get("id") != args.get("case_id"):
        return make_error(contract, "ACCESS_DENIED")
    allowed_actions = detail.get("allowed_actions")
    if not isinstance(allowed_actions, dict):
        return make_error(contract, "ACCESS_DENIED")
    if allowed_actions.get("read_audit") is not True:
        return make_error(contract, "ACCESS_DENIED")
    return None


def evaluate_scenario(
    scenario: dict[str, Any],
    contract: dict[str, Any],
    schemas: dict[str, dict[str, Any]],
) -> tuple[str, Any]:
    """Evaluate contract gates over synthetic fixtures (not a runtime implementation)."""
    if scenario.get("cancelled") is True:
        return "denied", make_error(contract, "CANCELLED")

    credential_state = scenario.get("credential_state")
    if credential_state in ("missing", "malformed"):
        return "denied", make_error(contract, "ACCESS_DENIED")
    if credential_state == "expired":
        return "denied", make_error(contract, "ACCESS_EXPIRED")
    if credential_state != "valid":
        return "denied", make_error(contract, "ACCESS_DENIED")

    identity_spec = scenario.get("identity")
    if not isinstance(identity_spec, dict):
        return "denied", make_error(contract, "ACCESS_DENIED")
    if identity_spec.get("timed_out") is True:
        return "denied", make_error(contract, "UPSTREAM_TIMEOUT")
    if identity_spec.get("transport_error") is True:
        return "denied", make_error(contract, "UPSTREAM_UNAVAILABLE")
    identity_status = identity_spec.get("http_status")
    if identity_status == 401:
        return "denied", make_error(contract, "ACCESS_EXPIRED")
    if isinstance(identity_status, int) and not isinstance(
        identity_status, bool
    ) and (identity_status == 429 or identity_status >= 500):
        return "denied", make_error(contract, "UPSTREAM_UNAVAILABLE")
    if identity_status != 200:
        return "denied", make_error(contract, "ACCESS_DENIED")
    identity_body_ref = identity_spec.get("body_fixture")
    if not isinstance(identity_body_ref, str):
        return "denied", make_error(contract, "ACCESS_DENIED")
    try:
        identity = load_json(fixture_path(identity_body_ref))
    except ContractFailure:
        return "denied", make_error(contract, "ACCESS_DENIED")
    if validate_schema(identity, schemas["identity-me.response.schema.json"]):
        return "denied", make_error(contract, "ACCESS_DENIED")
    if identity["tenant"]["id"] != scenario.get("configured_tenant_id"):
        return "denied", make_error(contract, "ACCESS_DENIED")
    if identity["actor"]["role"] != contract["auth"]["required_role"]:
        return "denied", make_error(contract, "ACCESS_DENIED")

    tool = scenario.get("tool")
    if tool not in contract["tools"]:
        return "denied", make_error(contract, "INVALID_ARGUMENTS")
    required_capabilities = contract["auth"]["required_capabilities"][tool]
    for capability in required_capabilities:
        if identity["capabilities"].get(capability) is not True:
            return "denied", make_error(contract, "ACCESS_DENIED")
    tool_meta = contract["tools"][tool]
    if tool_meta.get("requires_audit_opt_in") is True:
        if scenario.get("audit_enabled") is not True:
            return "denied", make_error(contract, "ACCESS_DENIED")

    args_ref = scenario.get("arguments_fixture")
    if not isinstance(args_ref, str):
        return "denied", make_error(contract, "INVALID_ARGUMENTS")
    args = load_json(fixture_path(args_ref))
    input_schema = schemas[Path(tool_meta["input_schema"]).name]
    if validate_schema(args, input_schema):
        return "denied", make_error(contract, "INVALID_ARGUMENTS")

    upstream_spec = scenario.get("upstream")
    if not isinstance(upstream_spec, dict):
        fail(f"scenario {scenario.get('id')} reached upstream validation without upstream fixture")
    if tool == "get_audit_summary":
        audit_case_error = authorize_audit_case(
            upstream_spec,
            identity,
            args,
            contract,
            f"scenario {scenario.get('id')} case_detail",
        )
        if audit_case_error is not None:
            return "denied", audit_case_error
    if upstream_spec.get("timed_out") is True:
        return "denied", make_error(contract, "UPSTREAM_TIMEOUT")
    if upstream_spec.get("transport_error") is True:
        return "denied", make_error(contract, "UPSTREAM_UNAVAILABLE")
    upstream_status = upstream_spec.get("http_status")
    if upstream_status == 401:
        return "denied", make_error(contract, "ACCESS_EXPIRED")
    if upstream_status == 403:
        return "denied", make_error(contract, "ACCESS_DENIED")
    if upstream_status == 404:
        return "denied", make_error(contract, "CASE_NOT_FOUND")
    if upstream_status != 200:
        return "denied", make_error(contract, "UPSTREAM_UNAVAILABLE")
    body_ref = upstream_spec.get("body_fixture")
    if not isinstance(body_ref, str):
        return "denied", make_error(contract, "INVALID_UPSTREAM_RESPONSE")
    try:
        upstream_body = load_json(fixture_path(body_ref))
    except ContractFailure:
        return "denied", make_error(contract, "INVALID_UPSTREAM_RESPONSE")
    response_bytes = checked_response_bytes(
        upstream_spec, upstream_body, f"scenario {scenario.get('id')}"
    )
    if response_bytes > contract["limits"]["upstream_response_bytes_max"]:
        return "denied", make_error(contract, "OUTPUT_LIMIT_EXCEEDED")

    output_schema = schemas[Path(tool_meta["output_schema"]).name]
    try:
        if tool == "list_cases":
            projected = project_list_cases(output_schema, upstream_body, args)
        elif tool == "get_case_summary":
            projected = project_case_summary(output_schema, upstream_body)
        elif tool == "get_audit_summary":
            projected = project_audit_summary(output_schema, upstream_body)
        else:
            fail(f"scenario {scenario.get('id')} has unhandled tool {tool}")
    except UpstreamInvalid:
        return "denied", make_error(contract, "INVALID_UPSTREAM_RESPONSE")
    if compact_bytes(projected) > tool_meta["max_output_bytes"]:
        return "denied", make_error(contract, "OUTPUT_LIMIT_EXCEEDED")
    return "allowed", projected


def main() -> int:
    failures: list[str] = []
    counts: dict[str, int] = {
        "sources_pinned": 0,
        "schemas_strict": 0,
        "schema_objects_strict": 0,
        "positive_inputs": 0,
        "positive_identities": 0,
        "positive_outputs": 0,
        "negative_schema_cases": 0,
        "scenarios_allowed": 0,
        "scenarios_denied": 0,
    }

    def check(condition: bool, message: str) -> None:
        if not condition:
            raise ContractFailure(message)

    contract = load_json(ROOT / "contract.json")
    check(contract.get("phase") == "4-wave-1b", "contract phase must be 4-wave-1b")
    check(len(contract.get("base_commit", "")) == 40, "base_commit must be a full SHA")
    check(
        contract["tools"]["get_audit_summary"]["audit_enabled_default"] is False,
        "get_audit_summary must be disabled by default",
    )
    check(contract["limits"]["retries"] == 0, "writes/reads must not be retried")
    check(contract["limits"]["shared_cache"] is False, "shared cache must be disabled")
    check(
        set(contract["tools"])
        == {"list_cases", "get_case_summary", "get_audit_summary"},
        "only the three read-only tools may be exposed",
    )

    for source in contract["sources"]:
        path = (ROOT.parent.parent / source["path"]).resolve()
        check(path.is_file(), f"pinned source missing: {source['path']}")
        source_bytes = path.read_bytes().replace(b"\r\n", b"\n")
        actual = hashlib.sha256(source_bytes).hexdigest()
        if actual != source["sha256"]:
            raise ContractFailure(
                f"source pin mismatch for {source['path']}: expected {source['sha256']}, got {actual}"
            )
        check(bool(source.get("symbols")), f"source {source['path']} needs symbols")
        counts["sources_pinned"] += 1

    forbidden = set(contract["forbidden_output_keys"])
    schemas: dict[str, dict[str, Any]] = {}
    for path in sorted((ROOT / "schemas").glob("*.json")):
        schema = load_json(path)
        objects = audit_schema_strictness(path.name, schema)
        schemas[path.name] = schema
        counts["schemas_strict"] += 1
        counts["schema_objects_strict"] += objects
    check(len(schemas) == 8, f"expected 8 strict schemas, found {len(schemas)}")

    for tool_name, meta in contract["tools"].items():
        check(meta.get("mutates") is False, f"{tool_name} must be read-only")
        check(Path(meta["input_schema"]).name in schemas, f"{tool_name} input schema missing")
        check(Path(meta["output_schema"]).name in schemas, f"{tool_name} output schema missing")
        check(meta["max_output_bytes"] > 0, f"{tool_name} needs output byte bound")
        check(meta["deadline_seconds"] <= 8, f"{tool_name} deadline exceeds 8s")

    catalog = load_json(ROOT / "fixtures" / "catalog.json")
    referenced: set[Path] = set()

    def ref(relative: str) -> tuple[Path, Any]:
        path = fixture_path(relative)
        referenced.add(path.resolve())
        return path, load_json(path)

    for case in catalog["positive_inputs"]:
        _, value = ref(case["fixture"])
        schema = schemas[Path(case["schema"]).name]
        ensure_no_errors(validate_schema(value, schema), f"positive input {case['id']} invalid")
        counts["positive_inputs"] += 1
    for case in catalog["positive_identities"]:
        _, value = ref(case["fixture"])
        ensure_no_errors(
            validate_schema(value, schemas["identity-me.response.schema.json"]),
            f"positive identity {case['id']} invalid",
        )
        counts["positive_identities"] += 1
    for case in catalog["positive_outputs"]:
        _, value = ref(case["fixture"])
        schema = schemas[Path(case["schema"]).name]
        ensure_no_errors(validate_schema(value, schema), f"positive output {case['id']} invalid")
        check(
            compact_bytes(value) <= case["max_bytes"],
            f"positive output {case['id']} exceeds {case['max_bytes']} bytes",
        )
        hits = find_forbidden_keys(value, forbidden)
        check(not hits, f"positive output {case['id']} leaked forbidden keys: {hits}")
        if Path(case["schema"]).name == "error.schema.json":
            code = value["error_code"]
            check(
                code in contract["errors"]
                and value["message"] == contract["errors"][code],
                f"error fixture {case['id']} does not match fixed error map",
            )
        counts["positive_outputs"] += 1
    for case in catalog["negative_schema_cases"]:
        _, value = ref(case["fixture"])
        schema = schemas[Path(case["schema"]).name]
        errors = validate_schema(value, schema)
        check(
            bool(errors),
            f"negative schema case {case['id']} unexpectedly validated against {case['schema']}",
        )
        counts["negative_schema_cases"] += 1

    scenarios = load_json(ROOT / "fixtures" / "scenarios.json")
    check(isinstance(scenarios, list) and scenarios, "scenarios must be a non-empty array")
    seen_scenarios: set[str] = set()
    for scenario in scenarios:
        scenario_id = scenario.get("id")
        check(isinstance(scenario_id, str) and scenario_id, "scenario id required")
        check(scenario_id not in seen_scenarios, f"duplicate scenario id {scenario_id}")
        seen_scenarios.add(scenario_id)
        if isinstance(scenario.get("arguments_fixture"), str):
            ref(scenario["arguments_fixture"])
        for section in ("identity", "upstream"):
            spec = scenario.get(section)
            if isinstance(spec, dict) and isinstance(spec.get("body_fixture"), str):
                ref(spec["body_fixture"])
            if section == "upstream" and isinstance(spec, dict):
                case_detail = spec.get("case_detail")
                if isinstance(case_detail, dict) and isinstance(
                    case_detail.get("body_fixture"), str
                ):
                    referenced.add(
                        fixture_path(case_detail["body_fixture"]).resolve()
                    )
        expected = scenario.get("expected")
        check(isinstance(expected, dict), f"scenario {scenario_id} missing expected")
        if isinstance(expected.get("output_fixture"), str):
            ref(expected["output_fixture"])
        if isinstance(expected.get("error_fixture"), str):
            ref(expected["error_fixture"])

        outcome, payload = evaluate_scenario(scenario, contract, schemas)
        if expected.get("outcome") == "allowed":
            check(outcome == "allowed", f"scenario {scenario_id} expected allowed, got {payload}")
            expected_output = load_json(fixture_path(expected["output_fixture"]))
            check(
                payload == expected_output,
                f"scenario {scenario_id} projection differs from expected output fixture",
            )
            tool = scenario["tool"]
            output_schema_name = Path(contract["tools"][tool]["output_schema"]).name
            ensure_no_errors(
                validate_schema(payload, schemas[output_schema_name]),
                f"scenario {scenario_id} output invalid",
            )
            check(
                compact_bytes(payload) <= contract["tools"][tool]["max_output_bytes"],
                f"scenario {scenario_id} output exceeds byte bound",
            )
            hits = find_forbidden_keys(payload, forbidden)
            check(not hits, f"scenario {scenario_id} output leaked forbidden keys: {hits}")
            upstream_ref = scenario["upstream"]["body_fixture"]
            upstream_body = load_json(fixture_path(upstream_ref))
            for key in expected.get("assert_upstream_contains", []):
                check(
                    contains_key(upstream_body, key),
                    f"scenario {scenario_id} upstream fixture lacks redaction witness key {key!r}",
                )
            for sentinel in expected.get("assert_upstream_contains_strings", []):
                check(
                    contains_string(upstream_body, sentinel),
                    f"scenario {scenario_id} upstream fixture lacks sentinel {sentinel!r}",
                )
            for sentinel in expected.get("assert_output_excludes_strings", []):
                check(
                    not contains_string(payload, sentinel),
                    f"scenario {scenario_id} output leaked free-text sentinel {sentinel!r}",
                )
            counts["scenarios_allowed"] += 1
        else:
            check(outcome == "denied", f"scenario {scenario_id} expected denied, got allowed")
            code = expected.get("error_code")
            check(
                payload["error_code"] == code,
                f"scenario {scenario_id} expected error {code}, got {payload['error_code']}",
            )
            check(
                payload["message"] == contract["errors"][code],
                f"scenario {scenario_id} message not fixed for {code}",
            )
            ensure_no_errors(
                validate_schema(payload, schemas["error.schema.json"]),
                f"scenario {scenario_id} error payload invalid",
            )
            check(
                not find_forbidden_keys(payload, forbidden),
                f"scenario {scenario_id} error payload leaked forbidden keys",
            )
            error_fixture = expected.get("error_fixture")
            if isinstance(error_fixture, str):
                expected_error = load_json(fixture_path(error_fixture))
                check(
                    payload == expected_error,
                    f"scenario {scenario_id} error differs from expected error fixture",
                )
            counts["scenarios_denied"] += 1

    fixture_root = ROOT / "fixtures"
    referenced.add((fixture_root / "catalog.json").resolve())
    referenced.add((fixture_root / "scenarios.json").resolve())
    for path in sorted(fixture_root.rglob("*.json")):
        if path.resolve() not in referenced:
            fail(f"unreferenced fixture file: {path.relative_to(ROOT)}")

    print("MCP contract validation OK")
    print(f"base_commit={contract['base_commit']}")
    for name, value in counts.items():
        print(f"{name}={value}")
    print(f"total_checks={sum(counts.values())}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ContractFailure as exc:
        print(f"CONTRACT VALIDATION FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
