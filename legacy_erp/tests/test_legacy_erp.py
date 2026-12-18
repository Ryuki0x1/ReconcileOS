import asyncio

import httpx
import pytest

from app.main import app


@pytest.fixture(autouse=True)
def erp_test_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("LEGACY_ERP_API_KEY", "reconcileos_erp_dev_key")
    monkeypatch.setenv("LEGACY_ERP_STATE_DB", str(tmp_path / "erp.db"))


def test_auth_receipts_and_validation():
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp") as client:
            assert (await client.get('/healthz')).json() == {'status': 'ok', 'service': 'legacy_erp'}
            assert (await client.get('/erp/v1/purchase-orders/PO-ACME-1001')).status_code == 401
            headers = {'X-ERP-API-Key': 'reconcileos_erp_dev_key', 'X-Tenant-Code': 'acme'}
            receipt = await client.get('/erp/v1/goods-receipts/PO-ACME-3003', headers=headers)
            assert receipt.json()['items'][0]['received_quantity'] == '75'
            assert (await client.get('/erp/v1/goods-receipts/missing', headers=headers)).status_code == 404
            assert (await client.post('/erp/v1/chaos/configure', headers=headers, json={'po_number': 'x', 'fail_503_count': -1})).status_code == 422
    asyncio.run(scenario())


def test_durable_tenant_scoped_postings():
    import importlib

    import app.main as module

    payload = {"tenant_id": "a", "decision": "APPROVE_POST", "payable_amount": "1.00", "currency": "USD", "note": "ok"}
    headers = {"X-ERP-API-Key": "reconcileos_erp_dev_key", "X-Idempotency-Key": "key"}
    async def post(application, body):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://erp") as client:
            return await client.post("/erp/v1/invoices/invoice/post-resolution", headers=headers, json=body)
    first = asyncio.run(post(module.app, payload)).json()
    restarted = importlib.reload(module)
    replay = asyncio.run(post(restarted.app, payload)).json()
    assert replay["replay"] is True and replay["erp_posting_id"] == first["erp_posting_id"]
    assert asyncio.run(post(restarted.app, {**payload, "note": "changed"})).status_code == 409
    other = asyncio.run(post(restarted.app, {**payload, "tenant_id": "b"})).json()
    assert other["erp_posting_id"] != first["erp_posting_id"] and not other["replay"]


def test_subcent_v1_rejected(monkeypatch):
    from app.main import PURCHASE_ORDERS, configure, purchase_order
    from app.schemas import ChaosConfig
    po = "subcent-test"
    monkeypatch.setitem(PURCHASE_ORDERS, po, {"po_number": po, "tenant_id": "acme", "vendor_code": "v", "vendor_name": "v", "currency": "USD", "items": [{"unit_price": "1.001"}]})
    configure(ChaosConfig(po_number=po, schema_version="v1"), "test-run")
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        purchase_order(po, "acme", "test-run")
    assert exc.value.status_code == 500


def test_missing_and_non_ascii_keys_rejected(monkeypatch):
    from fastapi import HTTPException

    from app.main import authenticate

    with pytest.raises(HTTPException) as exc:
        authenticate("é")
    assert exc.value.status_code == 401
    monkeypatch.delenv("LEGACY_ERP_API_KEY")
    with pytest.raises(HTTPException) as exc:
        authenticate("reconcileos_erp_dev_key")
    assert exc.value.status_code == 401


def test_nonlocal_dev_key_and_matching_non_ascii_rejected(monkeypatch):
    from fastapi import HTTPException

    from app.main import authenticate
    monkeypatch.setenv("APP_ENV", "staging")
    with pytest.raises(HTTPException) as exc:
        authenticate("reconcileos_erp_dev_key")
    assert exc.value.status_code == 401
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("LEGACY_ERP_API_KEY", "é")
    with pytest.raises(HTTPException) as exc:
        authenticate("é")
    assert exc.value.status_code == 401


def test_large_subcent_price_rejected_at_low_precision(monkeypatch):
    from decimal import localcontext

    from fastapi import HTTPException

    from app.main import PURCHASE_ORDERS, configure, purchase_order
    from app.schemas import ChaosConfig
    po = "large-subcent-test"
    monkeypatch.setitem(PURCHASE_ORDERS, po, {"po_number": po, "tenant_id": "acme", "vendor_code": "v", "vendor_name": "v", "currency": "USD", "items": [{"unit_price": "1234567890123456789012345.001"}]})
    configure(ChaosConfig(po_number=po, schema_version="v1"), "test-run")
    with localcontext() as ctx:
        ctx.prec = 6
        with pytest.raises(HTTPException) as exc:
            purchase_order(po, "acme", "test-run")
    assert exc.value.status_code == 500


def test_v1_cents_restrictive_context_and_aligned_bounds(monkeypatch):
    from decimal import (
        ROUND_HALF_EVEN,
        Context,
        Inexact,
        Overflow,
        Rounded,
        Underflow,
        localcontext,
    )

    from fastapi import HTTPException

    from app.main import PURCHASE_ORDERS, configure, purchase_order
    from app.schemas import ChaosConfig

    restrictive = Context(
        prec=2,
        rounding=ROUND_HALF_EVEN,
        Emin=-1,
        Emax=1,
        traps=[Inexact, Rounded, Overflow, Underflow],
    )
    for po_num, price_str, expected_cents in (
        ("v1-ordinary", "125.50", 12550),
        ("v1-trailing-zeros", "10.5000", 1050),
        ("v1-max-bound", "10000000000000000000000000000.00", 10**30),
    ):
        monkeypatch.setitem(
            PURCHASE_ORDERS,
            po_num,
            {
                "po_number": po_num,
                "tenant_id": "acme",
                "vendor_code": "v",
                "vendor_name": "v",
                "currency": "USD",
                "items": [{"unit_price": price_str}],
            },
        )
        configure(ChaosConfig(po_number=po_num, schema_version="v1"), "test-run")
        with localcontext(restrictive):
            res = purchase_order(po_num, "acme", "test-run")
        assert res["items"][0]["unit_cost_cents"] == expected_cents

    for bad_po, bad_price in (
        ("v1-over-max", "10000000000000000000000000000.01"),
        ("v1-huge-exp", "1E+100000"),
        ("v1-tiny-exp", "1E-100000"),
    ):
        monkeypatch.setitem(
            PURCHASE_ORDERS,
            bad_po,
            {
                "po_number": bad_po,
                "tenant_id": "acme",
                "vendor_code": "v",
                "vendor_name": "v",
                "currency": "USD",
                "items": [{"unit_price": bad_price}],
            },
        )
        configure(ChaosConfig(po_number=bad_po, schema_version="v1"), "test-run")
        with localcontext(restrictive), pytest.raises(HTTPException) as exc:
            purchase_order(bad_po, "acme", "test-run")
        assert exc.value.status_code == 500


def test_chaos_ownership_and_tenant_scope():
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp") as client:
            headers = {"X-ERP-API-Key": "reconcileos_erp_dev_key", "X-Tenant-Code": "acme", "X-Chaos-Run-Id": "test-run"}
            for kind in ("purchase-orders", "goods-receipts"):
                assert (await client.get(f"/erp/v1/{kind}/PO-NSTAR-1001", headers=headers)).status_code == 404
            config = {"po_number": "PO-ACME-1001", "schema_version": "v1", "owner_token": "run-a"}
            assert (await client.post("/erp/v1/chaos/configure", headers=headers, json=config)).status_code == 200
            assert (await client.post("/erp/v1/chaos/configure", headers=headers, json={**config, "owner_token": "run-b", "reset": True})).status_code == 409
            assert (await client.post("/erp/v1/chaos/configure", headers=headers, json={**config, "schema_version": "v2", "reset": True})).status_code == 200
    asyncio.run(scenario())


def test_chaos_is_run_scoped_and_shared_across_reloaded_workers():
    import importlib

    import app.main as worker

    async def scenario():
        headers = {"X-ERP-API-Key": "reconcileos_erp_dev_key", "X-Tenant-Code": "acme"}
        run_headers = {**headers, "X-Chaos-Run-Id": "run-a"}
        po = "/erp/v1/purchase-orders/PO-ACME-1001"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=worker.app), base_url="http://erp") as first:
            response = await first.post("/erp/v1/chaos/configure", headers=run_headers, json={"po_number": "PO-ACME-1001", "owner_token": "owner", "schema_version": "v1", "fail_503_count": 1})
            assert response.status_code == 200
            assert (await first.get(po, headers=headers)).json()["schema_version"] == "v2"
        restarted = importlib.reload(worker)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted.app), base_url="http://erp") as second:
            assert (await second.get(po, headers=run_headers)).status_code == 503
            assert (await second.get(po, headers=run_headers)).json()["schema_version"] == "v1"
            assert (await second.get(po, headers={**headers, "X-Chaos-Run-Id": "run-b"})).json()["schema_version"] == "v2"
    asyncio.run(scenario())
