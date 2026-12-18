import re
from functools import lru_cache
from typing import Literal
from uuid import UUID

from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import ArgumentError

_FORBIDDEN_DB_PASSWORD_MARKERS = (
    "app_local_dev_pw",
    "checkpoint_local_dev_pw",
    "migrator_local_dev_pw",
    "postgres_local_dev_pw",
    "change_me",
    "change-me",
    "placeholder",
    "local_dev_pw",
    "local_development",
)


_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


def _extract_dsn_passwords(dsn: str) -> list[str]:
    stripped = dsn.strip()
    if not stripped:
        return []
    passwords: list[str] = []
    if _URI_SCHEME_RE.match(stripped):
        try:
            url = make_url(stripped)
        except ArgumentError as exc:
            raise ValueError("invalid database URL") from exc
        if url.password is not None:
            passwords.append(url.password)
        query_pw = url.query.get("password")
        if isinstance(query_pw, str):
            passwords.append(query_pw)
        elif isinstance(query_pw, tuple):
            passwords.extend(query_pw)
        return passwords
    try:
        params = conninfo_to_dict(stripped)
    except ProgrammingError as exc:
        raise ValueError("invalid database URL") from exc
    conn_pw = params.get("password")
    if isinstance(conn_pw, str):
        passwords.append(conn_pw)
    return passwords


def _validate_nonlocal_db_urls(app_env: str, urls: tuple[str, ...]) -> None:
    if app_env == "local":
        return
    for dsn in urls:
        for pw in _extract_dsn_passwords(dsn):
            lower = pw.strip().lower()
            if not lower or any(
                marker in lower for marker in _FORBIDDEN_DB_PASSWORD_MARKERS
            ):
                raise ValueError("development database credentials are not allowed")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    app_env: Literal["local", "staging", "prod"] = "local"
    demo_mode: bool = False
    database_url_app: str
    database_url_migrator: str = ""
    database_url_checkpoint: str = ""
    database_url_checkpoint_ddl: str = ""
    jwt_secret_key: str
    jwt_issuer: str = "reconcileos"
    jwt_audience: str = "reconcileos-api"
    jwt_expire_minutes: int = 120
    legacy_erp_base_url: str = "http://legacy-erp:8001"
    legacy_erp_api_key: str = ""
    webhook_tenant_secrets: dict[str, str] = {}
    webhook_supplier_attesting_tenant_ids: set[str] = set()
    webhook_replay_window_seconds: int = 300
    llm_provider: Literal["mock", "azure"] = "mock"
    azure_openai_mode: Literal["classic", "foundry_v1"] = "classic"
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_api_version: str = "2024-10-21"
    azure_openai_deployment: str = "gpt-4o-mini"
    azure_openai_embedding_deployment: str = "text-embedding-3-small"
    azure_use_workload_identity: bool = False
    langsmith_tracing: bool = False
    langchain_tracing_v2: bool = False
    langsmith_api_key: str = ""
    langsmith_project: str = "reconcileos-fde"
    langgraph_strict_msgpack: bool = True
    vite_api_base_url: str = "http://localhost:8000"

    @model_validator(mode="after")
    def validate_security(self) -> "Settings":
        if len(self.jwt_secret_key.encode()) < 32:
            raise ValueError("JWT_SECRET_KEY must contain at least 32 bytes")
        if not self.legacy_erp_api_key.strip() or not self.legacy_erp_api_key.isascii():
            raise ValueError("LEGACY_ERP_API_KEY must be non-empty ASCII")
        _validate_nonlocal_db_urls(
            self.app_env,
            (
                self.database_url_app,
                self.database_url_checkpoint,
                self.database_url_migrator,
                self.database_url_checkpoint_ddl,
            ),
        )
        if not 1 <= self.webhook_replay_window_seconds <= 300:
            raise ValueError("webhook replay window must be between 1 and 300 seconds")
        if len(set(self.webhook_tenant_secrets.values())) != len(self.webhook_tenant_secrets):
            raise ValueError("webhook tenant secrets must be unique")
        for tenant_id, secret in self.webhook_tenant_secrets.items():
            if str(UUID(tenant_id)) != tenant_id:
                raise ValueError("webhook tenant IDs must be canonical UUIDs")
            if len(secret.encode()) < 32 or not secret.isascii():
                raise ValueError("webhook tenant secrets must contain at least 32 ASCII bytes")
            if self.app_env != "local" and any(
                marker in secret.lower() for marker in ("change-me", "change_me", "placeholder", "local_development")
            ):
                raise ValueError("a non-placeholder webhook tenant secret is required")
        for tenant_id in self.webhook_supplier_attesting_tenant_ids:
            if str(UUID(tenant_id)) != tenant_id:
                raise ValueError("attesting tenant IDs must be canonical UUIDs")
            if tenant_id not in self.webhook_tenant_secrets:
                raise ValueError("attesting tenant must have a webhook secret")
        if self.app_env != "local":
            key = self.jwt_secret_key.strip().lower()
            if any(
                marker in key
                for marker in ("change-me", "change_me", "local_development", "placeholder")
            ):
                raise ValueError("a non-placeholder JWT_SECRET_KEY is required")
            erp_key = self.legacy_erp_api_key.strip().lower()
            if any(
                marker in erp_key
                for marker in (
                    "change-me",
                    "change_me",
                    "placeholder",
                    "reconcileos_erp_dev_key",
                )
            ):
                raise ValueError("a non-placeholder LEGACY_ERP_API_KEY is required")
        if self.app_env == "prod" and self.demo_mode:
            raise ValueError("DEMO_MODE must be disabled in production")
        if self.jwt_expire_minutes <= 0:
            raise ValueError("JWT_EXPIRE_MINUTES must be positive")
        if (
            self.langsmith_tracing or self.langchain_tracing_v2
        ) and not self.langsmith_api_key:
            raise ValueError("tracing requires LANGSMITH_API_KEY")
        if self.llm_provider == "azure" and (
            not self.azure_openai_endpoint or not self.azure_openai_api_version
        ):
            raise ValueError("Azure endpoint and API version are required")
        return self


class MigrationSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    app_env: Literal["local", "staging", "prod"] = "local"
    database_url_migrator: str = ""
    database_url_checkpoint_ddl: str = ""
    langgraph_strict_msgpack: bool = True

    @model_validator(mode="after")
    def validate_security(self) -> "MigrationSettings":
        _validate_nonlocal_db_urls(
            self.app_env,
            (self.database_url_migrator, self.database_url_checkpoint_ddl),
        )
        return self


@lru_cache
def get_migration_settings() -> MigrationSettings:
    return MigrationSettings()


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
