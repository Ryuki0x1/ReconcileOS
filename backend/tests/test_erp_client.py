import asyncio
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from legacy_erp.app.main import app

from app.integrations.erp_client import ERPRetryExhaustedError, LegacyERPClient


@pytest.fixture(autouse=True)
def erp_test_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("LEGACY_ERP_API_KEY", "reconcileos_erp_dev_key")
    monkeypatch.setenv("LEGACY_ERP_STATE_DB", str(tmp_path / "erp.db"))


def run(coro):
    return asyncio.run(coro)


def test_drift_and_retry():
    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://erp") as admin:
            await admin.post('/erp/v1/chaos/configure', headers={'X-ERP-API-Key': 'reconcileos_erp_dev_key'}, json={'po_number': 'PO-ACME-5005', 'fail_503_count': 2, 'schema_version': 'v1', 'reset': True})
        async with LegacyERPClient('http://erp', 'reconcileos_erp_dev_key', transport=transport, base_backoff_seconds=0) as client:
            po = await client.get_purchase_order('PO-ACME-5005')
            assert str(po['items'][0]['unit_price']) == '12.50'
            assert [e.status_code for e in client.timeline_events] == [503, 503, 200]
            assert [e.attempt for e in client.timeline_events] == [1, 2, 3]
            assert client.timeline_events[-1].schema_version == 'v1'
            assert client.timeline_events[-1].schema_normalized is True
    run(scenario())


def test_exhaustion():
    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://erp') as admin:
            await admin.post('/erp/v1/chaos/configure', headers={'X-ERP-API-Key': 'reconcileos_erp_dev_key'}, json={'po_number': 'PO-ACME-5005', 'fail_503_count': 5, 'reset': True})
        async with LegacyERPClient('http://erp', 'reconcileos_erp_dev_key', transport=transport, base_backoff_seconds=0) as client:
            with pytest.raises(ERPRetryExhaustedError) as exc:
                await client.get_purchase_order('PO-ACME-5005')
            assert exc.value.operation == 'get_purchase_order'
            assert len(exc.value.events) == 4
    run(scenario())


def test_idempotency_and_timeout():
    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with LegacyERPClient('http://erp', 'reconcileos_erp_dev_key', transport=transport) as client:
            payload = {'tenant_id': 'acme', 'decision': 'APPROVE_POST', 'payable_amount': '1250.00', 'currency': 'USD', 'note': 'ok'}
            one = await client.post_resolution('INV-10482', 'test-key', payload)
            two = await client.post_resolution('INV-10482', 'test-key', payload)
            assert one['status'] == 'POSTED' and two['status'] == 'REPLAY'
            assert one['erp_posting_id'] == two['erp_posting_id']
        def timeout(request):
            raise httpx.ReadTimeout('timeout', request=request)
        async with LegacyERPClient('http://erp', 'key', transport=httpx.MockTransport(timeout)) as client:
            assert (await client.post_resolution('invoice', 'key', payload))['status'] == 'UNKNOWN_OUTCOME'
    run(scenario())


@pytest.mark.parametrize("version,price", [("v1", 1.5), ("v1", True), ("v2", 1.5), ("v3", "1.00")])
def test_reject_invalid_prices_and_versions(version, price):
    def handler(request):
        item = {"unit_cost_cents": price} if version == "v1" else {"unit_price": price}
        return httpx.Response(200, json={"schema_version": version, "po_num": "p", "vendor_cd": "v", "supplier_name": "v", "ccy": "USD", "items": [item]})
    async def scenario():
        async with LegacyERPClient("http://erp", "key", transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(ValueError):
                await client.get_purchase_order("p")
    run(scenario())


@pytest.mark.parametrize("failure", ["malformed", "protocol", "write", "conflict"])
def test_post_acknowledgement_failures(failure):
    def handler(request):
        if failure == "protocol":
            raise httpx.RemoteProtocolError("connection closed", request=request)
        if failure == "write":
            raise httpx.WriteError("write failed", request=request)
        if failure == "conflict":
            return httpx.Response(409, json={"detail": "conflict"})
        return httpx.Response(200, content=b"not json")
    async def scenario():
        async with LegacyERPClient("http://erp", "key", transport=httpx.MockTransport(handler)) as client:
            if failure == "conflict":
                with pytest.raises(httpx.HTTPStatusError) as exc:
                    await client.post_resolution("invoice", "key", {})
                assert exc.value.response.status_code == 409
            else:
                result = await client.post_resolution("invoice", "key", {})
                assert result["status"] == "UNKNOWN_OUTCOME" and result["ambiguous"] is True
                assert result["events"]
                if failure == "write":
                    assert result["reason"] == "WriteError"
                    assert client.timeline_events[-1].detail == "WriteError"
    run(scenario())


def test_nonlocal_security_settings():
    from pydantic import ValidationError

    from app.config import Settings

    base = {"database_url_app": "postgresql+psycopg://unused",
            "jwt_secret_key": "a-random-looking-key-with-32-bytes-minimum",
            "legacy_erp_api_key": "a-supplied-erp-key"}
    for overrides in (
        {"app_env": "staging", "jwt_secret_key": "local_development_only_change_this_secret_key"},
        {"app_env": "staging", "legacy_erp_api_key": ""},
        {"app_env": "staging", "legacy_erp_api_key": "reconcileos_erp_dev_key"},
        {"app_env": "prod", "demo_mode": True},
    ):
        with pytest.raises(ValidationError):
            Settings(**{**base, **overrides})


def test_v1_large_cents_ignore_ambient_precision():
    from decimal import Decimal, localcontext

    cents = 1234567890123456789012345678
    def handler(request):
        return httpx.Response(200, json={"schema_version": "v1", "po_num": "p", "vendor_cd": "v", "supplier_name": "v", "ccy": "USD", "items": [{"unit_cost_cents": cents}]})
    async def scenario():
        async with LegacyERPClient("http://erp", "key", transport=httpx.MockTransport(handler)) as client:
            with localcontext() as ctx:
                ctx.prec = 6
                result = await client.get_purchase_order("p")
                assert result["items"][0]["unit_price"] == Decimal("12345678901234567890123456.78")
    run(scenario())


@pytest.mark.parametrize("field", ["database_url_app", "database_url_checkpoint", "database_url_migrator", "database_url_checkpoint_ddl"])
@pytest.mark.parametrize("marker", ["app_local_dev_pw", "checkpoint_local_dev_pw", "migrator_local_dev_pw", "postgres_local_dev_pw"])
def test_nonlocal_dev_database_credentials_rejected(field, marker):
    from pydantic import ValidationError

    from app.config import Settings
    values = {"app_env": "staging", "database_url_app": "postgresql://safe",
              "jwt_secret_key": "a" * 40, "legacy_erp_api_key": "real-key"}
    values[field] = f"postgresql://user:{marker}@db/db"
    with pytest.raises(ValidationError):
        Settings(**values)


def test_missing_and_non_ascii_erp_key_rejected(monkeypatch):
    from pydantic import ValidationError

    from app.config import Settings
    monkeypatch.delenv("LEGACY_ERP_API_KEY", raising=False)
    for key in ("", "é"):
        with pytest.raises(ValidationError):
            Settings(app_env="local", database_url_app="postgresql://safe", jwt_secret_key="a" * 40, legacy_erp_api_key=key)


def test_invalid_post_payload_is_not_ambiguous():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"erp_posting_id": "p", "replay": False})

    async def scenario():
        async with LegacyERPClient(
            "http://erp", "key", transport=httpx.MockTransport(handler)
        ) as client:
            for bad_payload in ({"value": float("nan")}, {"note": "\ud800"}):
                with pytest.raises(ValueError):
                    await client.post_resolution("invoice", "key", bad_payload)
            with pytest.raises(ValueError):
                await client.post_resolution("invoice", "non-ascii-é", {"ok": True})
            for bad_key in ("key ", " key", "k ey", "key\r\nX-Inject: 1", ""):
                with pytest.raises(ValueError):
                    await client.post_resolution("invoice", bad_key, {"ok": True})
            assert calls == 0
            assert client.timeline_events == []

        for bad_api_key in ("", " ", "key ", " key", "k\tey", "é"):
            with pytest.raises(ValueError):
                LegacyERPClient("http://erp", bad_api_key)

    run(scenario())


def test_local_protocol_error_is_never_ambiguous():
    received = bytearray()

    async def handle_client(reader, writer):
        try:
            chunk = await asyncio.wait_for(reader.read(4096), timeout=0.5)
            received.extend(chunk)
        except TimeoutError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    async def scenario():
        server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            async with LegacyERPClient(f"http://127.0.0.1:{port}", "key") as client:
                with pytest.raises(httpx.LocalProtocolError):
                    await client._request(
                        "post_resolution",
                        "POST",
                        "/test",
                        headers={"X-Test": "trailing "},
                    )
                assert client.timeline_events == []
        finally:
            server.close()
            await server.wait_closed()
        assert bytes(received) == b""

    run(scenario())


def test_migration_settings_and_encoded_passwords_rejected(monkeypatch):
    from pydantic import ValidationError

    from app.config import MigrationSettings, Settings

    monkeypatch.delenv("DATABASE_URL_MIGRATOR", raising=False)
    monkeypatch.delenv("DATABASE_URL_CHECKPOINT_DDL", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)

    valid_mig = MigrationSettings(
        app_env="staging",
        database_url_migrator="postgresql+psycopg://reconcileos_migrator:S3cur3!Pr0dP@db:5432/reconcileos",
        database_url_checkpoint_ddl="postgresql://reconcileos_migrator:S3cur3!Pr0dP@db:5432/reconcileos?options=-csearch_path%3Dlanggraph_cp",
    )
    assert valid_mig.app_env == "staging"

    for bad_dsn in (
        "postgresql+psycopg://reconcileos_migrator:CHANGE_ME_LOCAL_ONLY@db:5432/reconcileos",
        "postgresql+psycopg://reconcileos_migrator:migrator_local_dev_pw@db:5432/reconcileos",
        "postgresql+psycopg://reconcileos_migrator:CHANGE%5FME%5FLOCAL%5FONLY@db:5432/reconcileos",
        "postgresql+psycopg://reconcileos_migrator@db:5432/reconcileos?password=CHANGE_ME_LOCAL_ONLY",
        "host=db dbname=reconcileos user=reconcileos_migrator password=CHANGE_ME_LOCAL_ONLY",
    ):
        with pytest.raises(ValidationError):
            MigrationSettings(app_env="staging", database_url_migrator=bad_dsn)
        with pytest.raises(ValidationError):
            Settings(
                app_env="staging",
                database_url_app=bad_dsn,
                jwt_secret_key="x" * 40,
                legacy_erp_api_key="real-prod-key",
            )

    strong_kw_url_app = (
        "host=db dbname=reconcileos user=reconcileos_checkpoint "
        "password=S3cur3!Pr0dP application_name=https://reconcileos.internal"
    )
    accepted_settings = Settings(
        app_env="staging",
        database_url_app="postgresql+psycopg://reconcileos_app:S3cur3!Pr0dP@db:5432/reconcileos",
        database_url_checkpoint=strong_kw_url_app,
        jwt_secret_key="x" * 40,
        legacy_erp_api_key="real-prod-key",
    )
    assert accepted_settings.database_url_checkpoint == strong_kw_url_app
    accepted_mig = MigrationSettings(
        app_env="staging",
        database_url_migrator="postgresql+psycopg://reconcileos_migrator:S3cur3!Pr0dP@db:5432/reconcileos",
        database_url_checkpoint_ddl=strong_kw_url_app,
    )
    assert accepted_mig.database_url_checkpoint_ddl == strong_kw_url_app

    weak_kw_url_app = (
        "host=db dbname=reconcileos user=reconcileos_checkpoint "
        "password=CHANGE_ME_LOCAL_ONLY application_name=https://reconcileos.internal"
    )
    with pytest.raises(ValidationError):
        Settings(
            app_env="staging",
            database_url_app="postgresql+psycopg://reconcileos_app:S3cur3!Pr0dP@db:5432/reconcileos",
            database_url_checkpoint=weak_kw_url_app,
            jwt_secret_key="x" * 40,
            legacy_erp_api_key="real-prod-key",
        )
    with pytest.raises(ValidationError):
        MigrationSettings(
            app_env="staging",
            database_url_migrator="postgresql+psycopg://reconcileos_migrator:S3cur3!Pr0dP@db:5432/reconcileos",
            database_url_checkpoint_ddl=weak_kw_url_app,
        )


def test_v1_cents_boundary_and_restrictive_decimal_context():
    from decimal import (
        ROUND_HALF_EVEN,
        Context,
        Decimal,
        Inexact,
        Overflow,
        Rounded,
        Underflow,
        localcontext,
    )

    from app.integrations.erp_client import MAX_V1_CENTS

    def make_handler(cents: int):
        def handler(request):
            return httpx.Response(
                200,
                json={
                    "schema_version": "v1",
                    "po_num": "p",
                    "vendor_cd": "v",
                    "supplier_name": "v",
                    "ccy": "USD",
                    "items": [{"unit_cost_cents": cents}],
                },
            )
        return handler

    restrictive = Context(
        prec=2,
        rounding=ROUND_HALF_EVEN,
        Emin=-1,
        Emax=1,
        traps=[Inexact, Rounded, Overflow, Underflow],
    )

    async def scenario():
        with localcontext(restrictive):
            async with LegacyERPClient(
                "http://erp", "key", transport=httpx.MockTransport(make_handler(12550))
            ) as client:
                po = await client.get_purchase_order("p")
                assert po["items"][0]["unit_price"] == Decimal("125.50")

            async with LegacyERPClient(
                "http://erp", "key", transport=httpx.MockTransport(make_handler(MAX_V1_CENTS))
            ) as client:
                po_max = await client.get_purchase_order("p")
                assert po_max["items"][0]["unit_price"] == Decimal("10000000000000000000000000000.00")

            async with LegacyERPClient(
                "http://erp", "key", transport=httpx.MockTransport(make_handler(MAX_V1_CENTS + 1))
            ) as client:
                with pytest.raises(ValueError):
                    await client.get_purchase_order("p")

    run(scenario())
