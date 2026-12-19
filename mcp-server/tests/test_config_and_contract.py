from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    ACME_TENANT,
    BASE_URL,
    CONTRACTS,
    TEST_TOKEN,
    load_fixture,
    make_config,
)
from reconcileos_mcp.config import (
    ACCESS_TOKEN_ENV,
    API_BASE_URL_ENV,
    AUDIT_ENABLED_ENV,
    TENANT_ID_ENV,
    ConfigError,
    load_config,
)
from reconcileos_mcp.contract import Contract, ContractError, load_contract
from reconcileos_mcp.errors import ToolFailure
from reconcileos_mcp.projections import parse_json_body


def _env(**overrides: str | None) -> dict[str, str]:
    base = {
        API_BASE_URL_ENV: BASE_URL,
        ACCESS_TOKEN_ENV: TEST_TOKEN,
        TENANT_ID_ENV: ACME_TENANT,
    }
    for key, value in overrides.items():
        if value is None:
            base.pop(key, None)
        else:
            base[key] = value
    return base


def test_load_config_valid_and_repr_redacts_token() -> None:
    config = load_config(_env())
    assert config.api_base_url == BASE_URL
    assert config.access_token == TEST_TOKEN
    assert config.tenant_id == ACME_TENANT
    assert config.audit_enabled is False
    assert TEST_TOKEN not in repr(config)


def test_config_audit_opt_in_requires_exact_true() -> None:
    assert load_config(_env(**{AUDIT_ENABLED_ENV: "true"})).audit_enabled is True
    for value in ("", "TRUE", "True", "1", "yes", " true", "true ", "false"):
        assert load_config(_env(**{AUDIT_ENABLED_ENV: value})).audit_enabled is False


@pytest.mark.parametrize(
    "overrides",
    [
        {API_BASE_URL_ENV: None},
        {ACCESS_TOKEN_ENV: None},
        {TENANT_ID_ENV: None},
        {API_BASE_URL_ENV: ""},
        {ACCESS_TOKEN_ENV: ""},
        {TENANT_ID_ENV: ""},
        {ACCESS_TOKEN_ENV: "token with space"},
        {ACCESS_TOKEN_ENV: "token\ninjection"},
        {ACCESS_TOKEN_ENV: "token:colon"},
        {ACCESS_TOKEN_ENV: "x" * 8193},
        {TENANT_ID_ENV: ACME_TENANT.upper()},
        {TENANT_ID_ENV: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaag"},
        {API_BASE_URL_ENV: "ftp://127.0.0.1:8000"},
        {API_BASE_URL_ENV: "http://api.example.com:8000"},
        {API_BASE_URL_ENV: "http://localhost.evil.example:8000"},
        {API_BASE_URL_ENV: "http://user:pass@127.0.0.1:8000"},
        {API_BASE_URL_ENV: "http://127.0.0.1:8000?x=1"},
        {API_BASE_URL_ENV: "http://127.0.0.1:8000#fragment"},
        {API_BASE_URL_ENV: "http://127.0.0.1:8000/prefix"},
        {API_BASE_URL_ENV: "http://127.0.0.1:8000\n"},
        {API_BASE_URL_ENV: "http://127.0.0.1:99999"},
        {API_BASE_URL_ENV: "http://127.0.0.1:0"},
        {API_BASE_URL_ENV: "http://127.0.0.1:8000\\evil"},
        {API_BASE_URL_ENV: "http://[::1]:8000"},
    ],
)
def test_load_config_rejects_unsafe_or_missing_values(overrides: dict[str, str | None]) -> None:
    env = _env()
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    if overrides == {API_BASE_URL_ENV: "http://[::1]:8000"}:
        assert load_config(env).api_base_url == "http://[::1]:8000"
        return
    with pytest.raises(ConfigError) as exc_info:
        load_config(env)
    message = str(exc_info.value)
    for value in overrides.values():
        if isinstance(value, str) and len(value) > 8:
            assert value not in message


def test_load_config_normalizes_loopback_url() -> None:
    config = load_config(_env(**{API_BASE_URL_ENV: "HTTP://LOCALHOST:8000/"}))
    assert config.api_base_url == "http://localhost:8000"
    assert load_config(_env(**{API_BASE_URL_ENV: "https://127.0.0.1"})).api_base_url == (
        "https://127.0.0.1"
    )


def test_load_config_reads_process_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(API_BASE_URL_ENV, BASE_URL)
    monkeypatch.setenv(ACCESS_TOKEN_ENV, TEST_TOKEN)
    monkeypatch.setenv(TENANT_ID_ENV, ACME_TENANT)
    monkeypatch.setenv(AUDIT_ENABLED_ENV, "true")
    config = load_config()
    assert config.audit_enabled is True


def test_contract_pins_and_tool_metadata(contract: Contract) -> None:
    assert contract.root == CONTRACTS.resolve()
    assert contract.tool_order == ("list_cases", "get_case_summary", "get_audit_summary")
    assert set(contract.tools) == set(contract.tool_order)
    assert contract.required_role == "auditor"
    assert contract.deadlines.identity_seconds == 2.0
    assert contract.deadlines.upstream_seconds == 5.0
    assert contract.deadlines.tool_seconds == 8.0
    assert contract.upstream_response_bytes_max == 262144
    assert contract.tools["list_cases"].max_output_bytes == 16384
    assert contract.tools["get_case_summary"].max_output_bytes == 32768
    assert contract.tools["get_audit_summary"].max_output_bytes == 16384
    assert contract.tools["get_audit_summary"].requires_audit_opt_in is True
    assert contract.tools["list_cases"].required_capabilities == ("read_evidence",)
    assert contract.tools["get_case_summary"].required_capabilities == ("read_evidence",)
    assert contract.tools["get_audit_summary"].required_capabilities == ("read_audit",)
    assert len(contract.schemas) == 8
    error_fixture = load_fixture("fixtures/outputs/error-access-denied.json")
    assert contract.validate("error.schema.json", error_fixture)


def test_contract_error_on_missing_or_corrupt_directory(tmp_path: Path) -> None:
    with pytest.raises(ContractError):
        load_contract(tmp_path)
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "contract.json").write_text("{not-json", encoding="utf-8")
    with pytest.raises(ContractError):
        load_contract(bad)


@pytest.mark.parametrize(
    "schema_name,value,expected",
    [
        (
            "get-case-summary.input.schema.json",
            {"case_id": "11111111-1111-4111-8111-111111111111\n"},
            False,
        ),
        (
            "get-case-summary.input.schema.json",
            {"case_id": "11111111-1111-4111-8111-111111111111"},
            True,
        ),
        ("get-case-summary.input.schema.json", {"case_id": "UPPERCASE"}, False),
        ("list-cases.input.schema.json", {"currency": "USD\n"}, False),
        ("list-cases.input.schema.json", {"currency": "usd"}, False),
        ("list-cases.input.schema.json", {"page": True}, False),
        ("list-cases.input.schema.json", {"page": 1.0}, False),
        ("list-cases.input.schema.json", {"page_size": 20}, True),
        ("list-cases.input.schema.json", {"page_size": 21}, False),
        ("list-cases.input.schema.json", {"min_variance": "10.00"}, False),
        (
            "list-cases.output.schema.json",
            {
                "page": 1,
                "total": 1,
                "items": [
                    {
                        "case_id": "11111111-1111-4111-8111-111111111111",
                        "status": "HITL_PAUSED",
                        "currency": "USD",
                        "invoice_total": 1250.0,
                        "matched_payable_total": "1050.0000",
                        "variance_amount": "200.0000",
                    }
                ],
            },
            False,
        ),
        (
            "error.schema.json",
            {
                "error_code": "ACCESS_DENIED",
                "message": "Access denied",
                "correlation_id": "synth-cid-0001",
                "detail": "leaked",
            },
            False,
        ),
        (
            "error.schema.json",
            {
                "error_code": "ACCESS_DENIED",
                "message": "Access denied",
                "correlation_id": "synth-cid-0001\n",
            },
            False,
        ),
        (
            "error.schema.json",
            {
                "error_code": "ACCESS_DENIED",
                "message": "Access denied",
                "correlation_id": "synth-cid-0001",
            },
            True,
        ),
    ],
)
def test_strict_schema_validator(
    contract: Contract, schema_name: str, value: Any, expected: bool
) -> None:
    assert contract.validate(schema_name, value) is expected


def test_parse_json_body_rejects_nonstandard_constants() -> None:
    for body in (b'{"page": NaN}', b'{"page": Infinity}', b"not-json", b"\xff\xfe"):
        with pytest.raises(ToolFailure) as exc_info:
            parse_json_body(body)
        assert exc_info.value.code == "INVALID_UPSTREAM_RESPONSE"
    assert parse_json_body(b'{"ok": true}') == {"ok": True}


def test_entrypoint_fails_closed_on_missing_config(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key in list(os.environ):
        if key.startswith("RECONCILEOS_"):
            monkeypatch.delenv(key, raising=False)
    from reconcileos_mcp.__main__ import main

    assert main() == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "RECONCILEOS_API_BASE_URL" in captured.err
    assert TEST_TOKEN not in captured.err


def test_get_only_client_rejects_non_loopback_base_url(contract: Contract) -> None:
    from reconcileos_mcp.config import ConfigError
    from reconcileos_mcp.http_adapter import GetOnlyClient

    with pytest.raises(ConfigError):
        GetOnlyClient(
            make_config(api_base_url="http://api.example.com:8000"),
            max_response_bytes=contract.upstream_response_bytes_max,
        )
