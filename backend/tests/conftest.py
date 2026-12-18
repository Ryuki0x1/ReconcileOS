import os

import pytest

from app.config import Settings


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url_app="postgresql+psycopg://unused",
        legacy_erp_api_key="test-erp-key",
        jwt_secret_key="test-signing-key-32-bytes-minimum!!",
        jwt_issuer="test-issuer",
        jwt_audience="test-audience",
    )


@pytest.fixture
def integration_urls() -> dict[str, str]:
    names = ("DATABASE_URL_APP", "DATABASE_URL_MIGRATOR", "DATABASE_URL_CHECKPOINT")
    urls = {name: os.environ.get(name, "") for name in names}
    if not all(urls.values()):
        pytest.skip("integration database URLs are not configured")
    return urls
