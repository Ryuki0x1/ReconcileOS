"""Load and validate the pinned Wave 1B contract files at runtime."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError
from jsonschema.validators import extend


class ContractError(ValueError):
    """Raised when pinned contract files are missing or malformed."""


def _strict_pattern(
    validator: Any, pattern: str, instance: Any, schema: Any
) -> Iterable[ValidationError]:
    # Contract patterns are anchored. Use fullmatch so a trailing newline can
    # never slip past Python's `$` behaviour.
    if isinstance(instance, str):
        try:
            matched = re.fullmatch(pattern, instance) is not None
        except re.error as exc:  # pragma: no cover - pinned patterns are valid
            raise ValidationError(f"invalid pattern: {exc}") from exc
        if not matched:
            yield ValidationError(f"{instance!r} does not match {pattern!r}")


_TYPE_CHECKER = Draft202012Validator.TYPE_CHECKER.redefine(
    "integer",
    lambda checker, instance: isinstance(instance, int) and not isinstance(instance, bool),
)
StrictValidator = extend(  # type: ignore[no-untyped-call]
    Draft202012Validator,
    {"pattern": _strict_pattern},
    type_checker=_TYPE_CHECKER,
)


@dataclass(frozen=True, slots=True)
class Deadlines:
    identity_seconds: float
    upstream_seconds: float
    tool_seconds: float


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    input_schema_name: str
    output_schema_name: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    max_output_bytes: int
    max_items: int | None
    page_size_default: int | None
    requires_audit_opt_in: bool
    required_capabilities: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Contract:
    root: Path
    raw: dict[str, Any]
    schemas: Mapping[str, dict[str, Any]]
    _validators: Mapping[str, Any]
    errors: Mapping[str, str]
    tools: Mapping[str, ToolSpec]
    tool_order: tuple[str, ...]
    required_role: str
    upstream_response_bytes_max: int
    deadlines: Deadlines
    forbidden_output_keys: frozenset[str]
    error_schema_name: str = "error.schema.json"
    identity_schema_name: str = "identity-me.response.schema.json"

    def validate(self, schema_name: str, instance: object) -> bool:
        validator = self._validators.get(schema_name)
        if validator is None:
            raise ContractError(f"unknown contract schema: {schema_name}")
        try:
            return bool(validator.is_valid(instance))
        except Exception:  # pragma: no cover - defensive fail-closed validation
            return False

    def error_payload(self, code: str, correlation_id: str) -> dict[str, str]:
        message = self.errors.get(code)
        if message is None:
            raise ContractError(f"unknown contract error code: {code}")
        return {
            "error_code": code,
            "message": message,
            "correlation_id": correlation_id,
        }


def default_contracts_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "contracts"


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot load contract file {path.name}") from exc


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ContractError(f"contract field {label} must be a non-empty string")
    return value


def _require_int(value: Any, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ContractError(f"contract field {label} must be an integer")
    return value


def load_contract(contracts_dir: Path | None = None) -> Contract:
    root = contracts_dir if contracts_dir is not None else default_contracts_dir()
    root = root.resolve()
    raw = _load_json(root / "contract.json")
    if not isinstance(raw, dict):
        raise ContractError("contract.json must be an object")

    schemas: dict[str, dict[str, Any]] = {}
    validators: dict[str, Any] = {}
    schema_dir = root / "schemas"
    try:
        paths = sorted(schema_dir.glob("*.json"))
    except OSError as exc:
        raise ContractError("cannot list contract schemas") from exc
    if not paths:
        raise ContractError("contract schemas are missing")
    for path in paths:
        schema = _load_json(path)
        if not isinstance(schema, dict):
            raise ContractError(f"schema {path.name} must be an object")
        try:
            Draft202012Validator.check_schema(schema)
        except Exception as exc:
            raise ContractError(f"invalid schema {path.name}") from exc
        schemas[path.name] = schema
        validators[path.name] = StrictValidator(schema)

    raw_tools = raw.get("tools")
    if not isinstance(raw_tools, dict) or not raw_tools:
        raise ContractError("contract tools must be an object")
    expected_tools = {"list_cases", "get_case_summary", "get_audit_summary"}
    if set(raw_tools) != expected_tools:
        raise ContractError("contract must expose exactly the three read-only tools")

    auth = raw.get("auth")
    if not isinstance(auth, dict):
        raise ContractError("contract auth block is missing")
    required_role = _require_str(auth.get("required_role"), "auth.required_role")
    required_caps = auth.get("required_capabilities")
    if not isinstance(required_caps, dict):
        raise ContractError("contract auth.required_capabilities is missing")

    limits = raw.get("limits")
    if not isinstance(limits, dict):
        raise ContractError("contract limits block is missing")
    timeouts = limits.get("timeouts_seconds")
    if not isinstance(timeouts, dict):
        raise ContractError("contract timeouts are missing")
    deadlines = Deadlines(
        identity_seconds=float(
            _require_int(timeouts.get("identity_seconds"), "identity_seconds")
        ),
        upstream_seconds=float(
            _require_int(timeouts.get("upstream_seconds"), "upstream_seconds")
        ),
        tool_seconds=float(
            _require_int(timeouts.get("tool_deadline_seconds"), "tool_deadline_seconds")
        ),
    )
    if not (0 < deadlines.identity_seconds <= 2):
        raise ContractError("identity deadline must be <= 2s")
    if not (0 < deadlines.upstream_seconds <= 5):
        raise ContractError("upstream deadline must be <= 5s")
    if not (0 < deadlines.tool_seconds <= 8):
        raise ContractError("tool deadline must be <= 8s")
    if limits.get("retries") != 0:
        raise ContractError("contract must disable retries")
    if limits.get("shared_cache") is not False:
        raise ContractError("contract must disable shared cache")
    upstream_cap = _require_int(limits.get("upstream_response_bytes_max"), "upstream cap")
    if upstream_cap <= 0 or upstream_cap > 262144:
        raise ContractError("invalid upstream response cap")

    errors_raw = raw.get("errors")
    if not isinstance(errors_raw, dict) or not errors_raw:
        raise ContractError("contract errors block is missing")
    errors: dict[str, str] = {}
    for code, message in errors_raw.items():
        errors[_require_str(code, "error code")] = _require_str(message, f"errors.{code}")

    tools: dict[str, ToolSpec] = {}
    for name in ("list_cases", "get_case_summary", "get_audit_summary"):
        meta = raw_tools.get(name)
        if not isinstance(meta, dict):
            raise ContractError(f"contract tool {name} is missing")
        if meta.get("mutates") is not False:
            raise ContractError(f"contract tool {name} must be read-only")
        input_schema_name = Path(
            _require_str(meta.get("input_schema"), f"{name}.input_schema")
        ).name
        output_schema_name = Path(
            _require_str(meta.get("output_schema"), f"{name}.output_schema")
        ).name
        if input_schema_name not in schemas or output_schema_name not in schemas:
            raise ContractError(f"contract tool {name} references a missing schema")
        caps_raw = required_caps.get(name)
        if not isinstance(caps_raw, list) or not all(isinstance(cap, str) for cap in caps_raw):
            raise ContractError(f"contract tool {name} capabilities are invalid")
        max_items = meta.get("max_items")
        if max_items is not None:
            max_items = _require_int(max_items, f"{name}.max_items")
        page_size_default = meta.get("page_size_default")
        if page_size_default is not None:
            page_size_default = _require_int(page_size_default, f"{name}.page_size_default")
        max_bytes = _require_int(meta.get("max_output_bytes"), f"{name}.max_output_bytes")
        if max_bytes <= 0:
            raise ContractError(f"contract tool {name} max_output_bytes must be positive")
        tools[name] = ToolSpec(
            name=name,
            description=_require_str(meta.get("description"), f"{name}.description"),
            input_schema_name=input_schema_name,
            output_schema_name=output_schema_name,
            input_schema=schemas[input_schema_name],
            output_schema=schemas[output_schema_name],
            max_output_bytes=max_bytes,
            max_items=max_items,
            page_size_default=page_size_default,
            requires_audit_opt_in=meta.get("requires_audit_opt_in") is True,
            required_capabilities=tuple(caps_raw),
        )

    if tools["get_audit_summary"].requires_audit_opt_in is not True:
        raise ContractError("audit summary must require deployment opt-in")
    if raw_tools["get_audit_summary"].get("audit_enabled_default") is not False:
        raise ContractError("audit summary must be disabled by default")

    forbidden_raw = raw.get("forbidden_output_keys")
    if not isinstance(forbidden_raw, list) or not all(isinstance(k, str) for k in forbidden_raw):
        raise ContractError("contract forbidden_output_keys is invalid")

    error_schema_name = Path(_require_str(raw.get("error_schema"), "error_schema")).name
    identity_schema_name = Path(
        _require_str(
            auth.get("identity_response_schema"),
            "auth.identity_response_schema",
        )
    ).name
    if error_schema_name not in schemas:
        raise ContractError("error schema is missing")
    if identity_schema_name not in schemas:
        raise ContractError("identity schema is missing")

    return Contract(
        root=root,
        raw=raw,
        schemas=schemas,
        _validators=validators,
        errors=errors,
        tools=tools,
        tool_order=("list_cases", "get_case_summary", "get_audit_summary"),
        required_role=required_role,
        upstream_response_bytes_max=upstream_cap,
        deadlines=deadlines,
        forbidden_output_keys=frozenset(forbidden_raw),
    )
