from unittest import TestCase

from app.domain.idempotency import compute_request_hash, evaluate_idempotency_record


def test_canonical_hash():
    assert compute_request_hash(
        {"b": 2, "a": {"z": 3, "y": 1}}
    ) == compute_request_hash({"a": {"y": 1, "z": 3}, "b": 2})
    with TestCase().assertRaises(TypeError):
        compute_request_hash({"invalid": float("nan")})
    for payload in ({"nested": [{"amount": 1.2}]}, {"nested": (1, {"amount": 0.0})}):
        with TestCase().assertRaises(TypeError):
            compute_request_hash(payload)


def test_idempotency_transitions():
    assert evaluate_idempotency_record(None, None, "h") == "PROCEED_NEW"
    for outcome, expected in (
        ("IN_FLIGHT", "CONFLICT_IN_FLIGHT"),
        ("ACCEPTED", "REPLAY_RETURN_EXISTING"),
        ("REPLAY_IGNORED", "REPLAY_RETURN_EXISTING"),
        ("FAILED", "RETRY_AFTER_FAILURE"),
        ("UNKNOWN", "RECONCILE_UNKNOWN"),
    ):
        assert evaluate_idempotency_record(outcome, "h", "h") == expected
        assert (
            evaluate_idempotency_record(outcome, "h", "other")
            == "CONFLICT_PAYLOAD_MISMATCH"
        )
    assert evaluate_idempotency_record("IN_FLIGHT", "h", "h", is_stale_in_flight=True) == "RETRY_AFTER_FAILURE"
    assert evaluate_idempotency_record("IN_FLIGHT", "h", "other", is_stale_in_flight=True) == "CONFLICT_PAYLOAD_MISMATCH"
    with TestCase().assertRaises(ValueError):
        evaluate_idempotency_record("BAD", "h", "h")
