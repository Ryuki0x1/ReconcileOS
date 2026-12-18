import hashlib
import hmac
import json
import os
import sqlite3
from contextlib import closing
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from threading import Lock
from typing import Any
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException

from .fixtures import PURCHASE_ORDERS, RECEIPTS
from .schemas import ChaosConfig, Resolution

MAX_V1_CENTS = 10**30
MAX_PRICE_STRING_LEN = 128


def _decimal_price_to_cents(raw: object) -> int:
    """Convert an exact Decimal price string into bounded integer cents regardless of context."""
    if not isinstance(raw, str) or len(raw) > MAX_PRICE_STRING_LEN:
        raise ValueError("invalid price")
    price = Decimal(raw)
    if not price.is_finite():
        raise ValueError("non-finite price")
    sign, digits, exp = price.as_tuple()
    if isinstance(exp, str):
        raise TypeError("non-finite price")
    coeff = 0
    for digit in digits:
        coeff = coeff * 10 + digit
    if coeff == 0:
        return 0
    shift = exp + 2
    if shift < 0:
        if -shift > len(digits):
            raise ValueError("sub-cent price")
        divisor = int("1" + "0" * (-shift))
        if coeff % divisor != 0:
            raise ValueError("sub-cent price")
        cents_abs = coeff // divisor
    else:
        if shift > 31:
            raise ValueError("price exceeds v1 cents ceiling")
        cents_abs = coeff * int("1" + "0" * shift)
    if cents_abs > MAX_V1_CENTS:
        raise ValueError("price exceeds v1 cents ceiling")
    return -cents_abs if sign else cents_abs

app = FastAPI()
_lock = Lock()
_chaos: dict[str, ChaosConfig] = {}


def authenticate(x_erp_api_key: str = Header(default="")) -> None:
    expected = os.getenv("LEGACY_ERP_API_KEY", "")
    if (not expected.strip() or not expected.isascii() or not x_erp_api_key
            or not x_erp_api_key.isascii()):
        raise HTTPException(status_code=401, detail="Invalid ERP API key")
    if os.getenv("APP_ENV", "local") != "local" and any(
        marker in expected.lower() for marker in
        ("reconcileos_erp_dev_key", "change-me", "change_me", "placeholder")
    ):
        raise HTTPException(status_code=401, detail="Invalid ERP API key")
    if not hmac.compare_digest(x_erp_api_key, expected):
        raise HTTPException(status_code=401, detail="Invalid ERP API key")


def check_chaos(po_number: str) -> str:
    with _lock:
        config = _chaos.get(po_number)
        if config and config.fail_503_count > 0:
            config.fail_503_count -= 1
            raise HTTPException(status_code=503, detail="Simulated ERP outage")
        return config.schema_version if config else "v2"


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    return {"status": "ok", "service": "legacy_erp"}


@app.post("/erp/v1/chaos/configure", dependencies=[Depends(authenticate)])
def configure(config: ChaosConfig) -> dict[str, Any]:
    with _lock:
        if config.reset:
            _chaos.pop(config.po_number, None)
        _chaos[config.po_number] = config.model_copy(deep=True)
    return {"status": "configured", "po_number": config.po_number}


@app.get("/erp/v1/purchase-orders/{po_number}", dependencies=[Depends(authenticate)])
def purchase_order(po_number: str) -> dict[str, Any]:
    version = check_chaos(po_number)
    if po_number not in PURCHASE_ORDERS:
        raise HTTPException(status_code=404, detail="Purchase order not found")
    po = deepcopy(PURCHASE_ORDERS[po_number])
    po["schema_version"] = version
    if version == "v1":
        po["po_num"] = po.pop("po_number")
        po["vendor_cd"] = po.pop("vendor_code")
        po["supplier_name"] = po.pop("vendor_name")
        po["ccy"] = po.pop("currency")
        for item in po["items"]:
            try:
                item["unit_cost_cents"] = _decimal_price_to_cents(
                    item.pop("unit_price")
                )
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=500, detail="Price cannot be represented in cents"
                ) from exc
    return po


@app.get("/erp/v1/goods-receipts/{po_number}", dependencies=[Depends(authenticate)])
def goods_receipt(po_number: str) -> dict[str, Any]:
    check_chaos(po_number)
    if po_number not in RECEIPTS:
        raise HTTPException(status_code=404, detail="Goods receipt not found")
    return deepcopy(RECEIPTS[po_number])


@app.post("/erp/v1/invoices/{invoice_id}/post-resolution", dependencies=[Depends(authenticate)])
def post_resolution(invoice_id: str, resolution: Resolution,
                    x_idempotency_key: str = Header(min_length=1)) -> dict[str, Any]:
    payload = json.dumps(resolution.model_dump(), sort_keys=True, separators=(",", ":"))
    payload_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    with closing(sqlite3.connect(os.getenv("LEGACY_ERP_STATE_DB", "/tmp/legacy_erp_state.db"))) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS postings (
            tenant_id TEXT NOT NULL, invoice_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
            payload_hash TEXT NOT NULL, posting_id TEXT NOT NULL,
            PRIMARY KEY (tenant_id, invoice_id, idempotency_key))""")
        db.execute("BEGIN IMMEDIATE")
        key = (resolution.tenant_id, invoice_id, x_idempotency_key)
        previous = db.execute("SELECT payload_hash, posting_id FROM postings WHERE tenant_id = ? AND invoice_id = ? AND idempotency_key = ?", key).fetchone()
        if previous:
            if previous[0] != payload_hash:
                raise HTTPException(status_code=409, detail="Idempotency key reused with different payload")
            return {"erp_posting_id": previous[1], "replay": True}
        posting_id = str(uuid4())
        db.execute("INSERT INTO postings VALUES (?, ?, ?, ?, ?)", (*key, payload_hash, posting_id))
    return {"erp_posting_id": posting_id, "replay": False}
