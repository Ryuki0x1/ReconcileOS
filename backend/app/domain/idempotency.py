"""Pure transition selection; persistence and atomic reservation belong to the caller."""

import hashlib
import json
from collections.abc import Mapping
from enum import Enum
from typing import Any, Literal


class IdempotencyOutcome(str, Enum):
    IN_FLIGHT = "IN_FLIGHT"
    ACCEPTED = "ACCEPTED"
    REPLAY_IGNORED = "REPLAY_IGNORED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


IdempotencyAction = Literal[
    "PROCEED_NEW",
    "REPLAY_RETURN_EXISTING",
    "CONFLICT_PAYLOAD_MISMATCH",
    "CONFLICT_IN_FLIGHT",
    "RECONCILE_UNKNOWN",
    "RETRY_AFTER_FAILURE",
]


def compute_request_hash(payload: Mapping[str, Any]) -> str:
    if not isinstance(payload, Mapping):
        raise TypeError("payload must be a mapping")
    pending: list[Any] = [payload]
    visited: set[int] = set()
    while pending:
        value = pending.pop()
        if isinstance(value, float):
            raise TypeError("Binary floats are not allowed in request payloads")
        if isinstance(value, (Mapping, list, tuple)):
            if id(value) in visited:
                continue
            visited.add(id(value))
            if isinstance(value, Mapping):
                pending.extend(value.keys())
                pending.extend(value.values())
            else:
                pending.extend(value)
    encoded = json.dumps(
        dict(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def evaluate_idempotency_record(
    existing_outcome: IdempotencyOutcome | str | None,
    existing_request_hash: str | None,
    incoming_request_hash: str,
    *,
    is_stale_in_flight: bool = False,
) -> IdempotencyAction:
    if not incoming_request_hash:
        raise ValueError("incoming request hash is required")
    if existing_outcome is None:
        if existing_request_hash is not None:
            raise ValueError("orphaned request hash")
        return "PROCEED_NEW"
    outcome = IdempotencyOutcome(existing_outcome)
    if not existing_request_hash:
        raise ValueError("existing request hash is required")
    if existing_request_hash != incoming_request_hash:
        return "CONFLICT_PAYLOAD_MISMATCH"
    if outcome in (IdempotencyOutcome.ACCEPTED, IdempotencyOutcome.REPLAY_IGNORED):
        return "REPLAY_RETURN_EXISTING"
    if outcome == IdempotencyOutcome.IN_FLIGHT:
        if is_stale_in_flight:
            return "RETRY_AFTER_FAILURE"
        return "CONFLICT_IN_FLIGHT"
    if outcome == IdempotencyOutcome.UNKNOWN:
        return "RECONCILE_UNKNOWN"
    return "RETRY_AFTER_FAILURE"
