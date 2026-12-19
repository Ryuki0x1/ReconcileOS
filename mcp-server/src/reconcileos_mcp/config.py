"""Protected launcher configuration for the optional ReconcileOS MCP server."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

API_BASE_URL_ENV = "RECONCILEOS_API_BASE_URL"
ACCESS_TOKEN_ENV = "RECONCILEOS_MCP_ACCESS_TOKEN"  # noqa: S105 - env var name
TENANT_ID_ENV = "RECONCILEOS_MCP_TENANT_ID"
AUDIT_ENABLED_ENV = "RECONCILEOS_MCP_AUDIT_ENABLED"

TENANT_ID_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
# RFC 6750 b64token subset: no whitespace, control characters, or separators.
ACCESS_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~+/=-]{1,8192}")
MAX_TOKEN_LENGTH = 8192
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class ConfigError(ValueError):
    """Safe configuration failure; messages never include configured values."""


@dataclass(frozen=True, slots=True)
class McpConfig:
    api_base_url: str
    access_token: str | None = field(repr=False)
    tenant_id: str
    audit_enabled: bool = False


def token_is_usable(token: str | None) -> bool:
    return (
        isinstance(token, str)
        and len(token) <= MAX_TOKEN_LENGTH
        and ACCESS_TOKEN_PATTERN.fullmatch(token) is not None
    )


def tenant_id_is_valid(tenant_id: object) -> bool:
    return isinstance(tenant_id, str) and TENANT_ID_PATTERN.fullmatch(tenant_id) is not None


def normalize_local_base_url(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise ConfigError(f"invalid {API_BASE_URL_ENV}")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ConfigError(f"invalid {API_BASE_URL_ENV}")
    if "\\" in value:
        raise ConfigError(f"invalid {API_BASE_URL_ENV}")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ConfigError(f"invalid {API_BASE_URL_ENV}") from exc
    if parsed.scheme not in {"http", "https"}:
        raise ConfigError(f"invalid {API_BASE_URL_ENV}")
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError(f"invalid {API_BASE_URL_ENV}")
    if parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
        raise ConfigError(f"invalid {API_BASE_URL_ENV}")
    if host is None or host.lower() not in LOOPBACK_HOSTS:
        raise ConfigError(f"invalid {API_BASE_URL_ENV}")
    host = host.lower()
    if port is not None and not 1 <= port <= 65535:
        raise ConfigError(f"invalid {API_BASE_URL_ENV}")
    host_part = f"[{host}]" if ":" in host else host
    port_part = f":{port}" if port is not None else ""
    return f"{parsed.scheme}://{host_part}{port_part}"


def load_config(env: Mapping[str, str] | None = None) -> McpConfig:
    source = os.environ if env is None else env
    base_url_raw = source.get(API_BASE_URL_ENV)
    if base_url_raw is None:
        raise ConfigError(f"missing {API_BASE_URL_ENV}")
    base_url = normalize_local_base_url(base_url_raw)

    token = source.get(ACCESS_TOKEN_ENV)
    if not token_is_usable(token):
        raise ConfigError(f"missing or invalid {ACCESS_TOKEN_ENV}")

    tenant_id = source.get(TENANT_ID_ENV)
    if not tenant_id_is_valid(tenant_id):
        raise ConfigError(f"missing or invalid {TENANT_ID_ENV}")
    assert tenant_id is not None

    audit_enabled = source.get(AUDIT_ENABLED_ENV) == "true"
    return McpConfig(
        api_base_url=base_url,
        access_token=token,
        tenant_id=tenant_id,
        audit_enabled=audit_enabled,
    )
