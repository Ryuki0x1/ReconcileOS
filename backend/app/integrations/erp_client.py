import asyncio
import json
import time
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Self
from urllib.parse import quote

import httpx

MAX_V1_CENTS = 10**30


def _validate_header_token(name: str, value: str) -> str:
    """Require non-empty printable ASCII without whitespace or control characters."""
    if not isinstance(value, str) or not value or any(
        ord(ch) < 0x21 or ord(ch) > 0x7E for ch in value
    ):
        raise ValueError(
            f"{name} must be non-empty printable ASCII without whitespace"
        )
    return value


def _cents_to_decimal(cents: object) -> Decimal:
    """Convert bounded integer cents to exact USD-scale Decimal regardless of context."""
    if not isinstance(cents, int) or isinstance(cents, bool) or abs(cents) > MAX_V1_CENTS:
        raise ValueError("ERP cents must be an integer within bounds")
    sign = 1 if cents < 0 else 0
    digits = tuple(int(ch) for ch in str(abs(cents)))
    return Decimal((sign, digits, -2))


@dataclass(frozen=True)
class ERPAttemptEvent:
    operation: str
    attempt: int
    status_code: int | None
    schema_version: str | None
    schema_normalized: bool
    duration_ms: float
    detail: str


class ERPRetryExhaustedError(Exception):
    def __init__(self, operation: str, events: list[ERPAttemptEvent]) -> None:
        self.operation = operation
        self.events = events
        super().__init__(f"ERP {operation} exhausted after {len(events)} attempts")


class LegacyERPClient:
    def __init__(self, base_url: str, api_key: str, timeout_seconds: float = 5.0,
                 max_retries: int = 3, base_backoff_seconds: float = 0.05,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        if max_retries < 0 or timeout_seconds <= 0 or base_backoff_seconds < 0:
            raise ValueError("Invalid retry or timeout configuration")
        _validate_header_token("api_key", api_key)
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.timeline_events: list[ERPAttemptEvent] = []
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout_seconds,
                                         headers={"X-ERP-API-Key": api_key}, transport=transport)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, operation: str, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        events: list[ERPAttemptEvent] = []
        for attempt in range(1, self.max_retries + 2):
            # Build requests outside transport error handling so client encoding failures raise deterministically.
            request = self._client.build_request(method, path, **kwargs)
            start = time.monotonic()
            status = None
            version = None
            normalized = False
            try:
                response = await self._client.send(request)
                status = response.status_code
                if status in (429, 503):
                    detail = f"HTTP {status}"
                else:
                    response.raise_for_status()
                    raw = response.json()
                    if not isinstance(raw, dict):
                        raise ValueError("ERP response JSON must be an object")
                    data: dict[str, Any] = raw
                    version = data.get("schema_version")
                    if operation == "get_purchase_order" and version not in ("v1", "v2"):
                        raise ValueError("Unsupported ERP schema version")
                    if operation == "get_purchase_order" and version == "v1":
                        data["po_number"] = data.pop("po_num")
                        data["vendor_code"] = data.pop("vendor_cd")
                        data["vendor_name"] = data.pop("supplier_name")
                        data["currency"] = data.pop("ccy")
                        for item in data["items"]:
                            item["unit_price"] = _cents_to_decimal(item.pop("unit_cost_cents"))
                        normalized = True
                    elif operation == "get_purchase_order":
                        for item in data["items"]:
                            price = item.get("unit_price")
                            if not isinstance(price, str):
                                raise ValueError("ERP unit_price must be a decimal string")  # noqa: TRY004
                            try:
                                parsed = Decimal(price)
                            except InvalidOperation as exc:
                                raise ValueError("Invalid ERP unit_price") from exc
                            if not parsed.is_finite():
                                raise ValueError("Invalid ERP unit_price")
                    if method == "POST" and (not isinstance(data.get("replay"), bool) or not isinstance(data.get("erp_posting_id"), str) or not data["erp_posting_id"]):
                        raise ValueError("Malformed ERP acknowledgement")
                    event = ERPAttemptEvent(operation, attempt, status, version, normalized,
                                            (time.monotonic() - start) * 1000, "success")
                    self.timeline_events.append(event)
                    return data
            except (httpx.TimeoutException, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError,
                    httpx.CloseError, httpx.DecodingError, ValueError) as exc:
                detail = type(exc).__name__
                if method == "POST":
                    event = ERPAttemptEvent(operation, attempt, status, version, False,
                                            (time.monotonic() - start) * 1000, detail)
                    events.append(event)
                    self.timeline_events.append(event)
                    return {"status": "UNKNOWN_OUTCOME", "ambiguous": True,
                            "reason": detail, "events": [asdict(item) for item in events]}
                if not isinstance(exc, httpx.TimeoutException):
                    raise
            except httpx.ConnectError as exc:
                detail = type(exc).__name__
            except httpx.HTTPStatusError:
                self.timeline_events.append(ERPAttemptEvent(operation, attempt, status, None, False,
                                            (time.monotonic() - start) * 1000, f"HTTP {status}"))
                raise
            event = ERPAttemptEvent(operation, attempt, status, version, normalized,
                                    (time.monotonic() - start) * 1000, detail)
            events.append(event)
            self.timeline_events.append(event)
            if attempt <= self.max_retries:
                await asyncio.sleep(self.base_backoff_seconds * (2 ** (attempt - 1)))
        raise ERPRetryExhaustedError(operation, events)

    async def get_purchase_order(self, po_number: str) -> dict[str, Any]:
        return await self._request("get_purchase_order", "GET", f"/erp/v1/purchase-orders/{quote(po_number, safe='')}")

    async def get_goods_receipt(self, po_number: str) -> dict[str, Any]:
        return await self._request("get_goods_receipt", "GET", f"/erp/v1/goods-receipts/{quote(po_number, safe='')}")

    async def post_resolution(self, invoice_id: str, idempotency_key: str,
                              payload: dict[str, Any]) -> dict[str, Any]:
        _validate_header_token("idempotency_key", idempotency_key)
        body_bytes = json.dumps(
            payload, allow_nan=False, ensure_ascii=False
        ).encode("utf-8")
        result = await self._request(
            "post_resolution",
            "POST",
            f"/erp/v1/invoices/{quote(invoice_id, safe='')}/post-resolution",
            headers={
                "X-Idempotency-Key": idempotency_key,
                "Content-Type": "application/json",
            },
            content=body_bytes,
        )
        if result.get("status") != "UNKNOWN_OUTCOME":
            result["status"] = "REPLAY" if result["replay"] else "POSTED"
        return result
