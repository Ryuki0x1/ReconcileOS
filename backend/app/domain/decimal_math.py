"""Deterministic, currency-aware invoice, purchase order and receipt matching."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Literal, cast

DecimalInput = Decimal | str | int


class MixedCurrencyError(ValueError):
    """Evidence currencies disagree."""


def as_decimal(value: DecimalInput) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)):
        raise TypeError("Expected Decimal, string or integer")
    number = Decimal(value)
    if not number.is_finite():
        raise ValueError("Decimal must be finite")
    if (
        len(number.as_tuple().digits) > 30
        or abs(cast(int, number.as_tuple().exponent)) > 18
    ):
        raise ValueError("Decimal must be finite with at most 30 digits and scale 18")
    return number


def to_decimal_str(val: Decimal | None, places: int = 4) -> str | None:
    if val is None:
        return None
    if not isinstance(places, int) or isinstance(places, bool) or not 0 <= places <= 18:
        raise ValueError("places must be between 0 and 18")
    with localcontext() as ctx:
        ctx.prec = 100
        if not isinstance(val, Decimal) or not val.is_finite():
            raise ValueError("val must be a finite Decimal")
        return format(
            val.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP), "f"
        )


def _currency(value: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 3
        or not value.isascii()
        or not value.isalpha()
        or value != value.upper()
    ):
        raise ValueError("currency must be an uppercase three-letter code")


def _line_values(
    line_id: str, sku: str, currency: str, quantity: DecimalInput
) -> Decimal:
    if not line_id and not sku:
        raise ValueError("A line ID or SKU is required")
    _currency(currency)
    result = as_decimal(quantity)
    if result < 0:
        raise ValueError("quantity must be nonnegative")
    return result


@dataclass(frozen=True)
class InvoiceLine:
    line_id: str
    sku: str
    quantity: DecimalInput
    unit_price: DecimalInput
    currency: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "quantity",
            _line_values(self.line_id, self.sku, self.currency, self.quantity),
        )
        price = as_decimal(self.unit_price)
        if price < 0:
            raise ValueError("unit price must be nonnegative")
        object.__setattr__(self, "unit_price", price)


@dataclass(frozen=True)
class PurchaseOrderLine(InvoiceLine):
    pass


@dataclass(frozen=True)
class GoodsReceiptLine:
    line_id: str
    sku: str
    quantity: DecimalInput
    currency: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "quantity",
            _line_values(self.line_id, self.sku, self.currency, self.quantity),
        )


@dataclass(frozen=True)
class Invoice:
    currency: str
    lines: list[InvoiceLine]
    total: DecimalInput | None = None
    tax_amount: DecimalInput = Decimal(0)
    fee_amount: DecimalInput = Decimal(0)
    rounding_adjustment: DecimalInput = Decimal(0)

    def __post_init__(self) -> None:
        for name in ("tax_amount", "fee_amount", "rounding_adjustment"):
            value = as_decimal(getattr(self, name))
            if name != "rounding_adjustment" and value < 0:
                raise ValueError(f"{name} must be nonnegative")
            if name == "rounding_adjustment" and abs(value) > Decimal("1.00"):
                raise ValueError("rounding adjustment exceeds allowed bound")
            object.__setattr__(self, name, value)


@dataclass(frozen=True)
class PurchaseOrder:
    currency: str
    lines: list[PurchaseOrderLine]


@dataclass(frozen=True)
class GoodsReceipt:
    currency: str
    lines: list[GoodsReceiptLine]


@dataclass(frozen=True)
class LineMatchResult:
    line_id: str
    sku: str
    invoice_qty: Decimal
    invoice_unit_price: Decimal
    invoice_amount: Decimal
    po_qty: Decimal | None
    po_unit_price: Decimal | None
    po_amount: Decimal | None
    receipt_qty: Decimal | None
    amount_delta: Decimal | None
    received_qty_delta: Decimal | None
    unit_price_delta: Decimal | None
    unit_price_pct_delta: Decimal | None
    unit_price_pct_status: Literal["APPLICABLE", "NOT_APPLICABLE", "MISSING_EVIDENCE"]
    eligible_payable_amount: Decimal
    evidence_status: Literal[
        "MATCHED", "VARIANCE", "MISSING_EVIDENCE", "NOT_APPLICABLE"
    ]
    identifier_conflict: bool = False
    conflict_reason: str | None = None


@dataclass(frozen=True)
class ThreeWayMatchResult:
    currency: str
    lines: list[LineMatchResult]
    invoice_total: Decimal
    matched_payable_total: Decimal
    variance_amount: Decimal
    variance_pct: Decimal | None
    has_missing_evidence: bool
    line_subtotal: Decimal
    expected_header_total: Decimal
    header_reconciliation_delta: Decimal
    header_reconciled: bool
    line_variance_total: Decimal
    has_line_variance: bool
    exposure_amount: Decimal


def _find[EvidenceLine: (PurchaseOrderLine, GoodsReceiptLine)](
    line: InvoiceLine, candidates: list[EvidenceLine], used: set[int]
) -> tuple[tuple[int, EvidenceLine] | None, str | None]:
    available = [(i, item) for i, item in enumerate(candidates) if i not in used]
    matches = [
        (i, item)
        for i, item in available
        if line.line_id and item.line_id == line.line_id
    ]
    if matches:
        if any(line.sku and item.sku and line.sku != item.sku for _, item in matches):
            return None, "line_id matches but sku conflicts"
    else:
        matches = [
            (i, item) for i, item in available if line.sku and item.sku == line.sku
        ]
        if any(
            line.line_id and item.line_id and line.line_id != item.line_id
            for _, item in matches
        ):
            return None, "sku matches but line_id conflicts"
    if len(matches) > 1:
        raise ValueError("Ambiguous evidence line")
    return (matches[0] if matches else None), None


def compute_three_way_match(
    invoice: Invoice | str,
    invoice_lines: list[InvoiceLine] | None = None,
    po: PurchaseOrder | list[PurchaseOrderLine] | None = None,
    receipt: GoodsReceipt | list[GoodsReceiptLine] | None = None,
) -> ThreeWayMatchResult:
    if isinstance(invoice, Invoice):
        if invoice_lines is not None:
            raise ValueError("invoice_lines must be omitted with Invoice")
        currency, lines, total = invoice.currency, invoice.lines, invoice.total
        tax, fee, rounding = map(
            as_decimal,
            (invoice.tax_amount, invoice.fee_amount, invoice.rounding_adjustment),
        )
    else:
        if invoice_lines is None:
            raise ValueError("invoice_lines are required")
        currency, lines, total = invoice, invoice_lines, None
        tax = fee = rounding = Decimal(0)
    _currency(currency)
    if not lines:
        raise ValueError("At least one invoice line is required")
    for evidence in (po, receipt):
        if (
            isinstance(evidence, (PurchaseOrder, GoodsReceipt))
            and evidence.currency != currency
        ):
            raise MixedCurrencyError("Evidence header currency differs from invoice")
    po_lines = po.lines if isinstance(po, PurchaseOrder) else po or []
    receipt_lines = (
        receipt.lines if isinstance(receipt, GoodsReceipt) else receipt or []
    )
    if any(
        line.currency != currency
        for group in (lines, po_lines, receipt_lines)
        for line in group
    ):
        raise MixedCurrencyError("Evidence line currency differs from invoice")
    used_po: set[int] = set()
    used_receipt: set[int] = set()
    results: list[LineMatchResult] = []
    with localcontext() as ctx:
        ctx.prec = 100
        for line in lines:
            p, p_conflict = _find(line, po_lines, used_po)
            r, r_conflict = _find(line, receipt_lines, used_receipt)
            conflict = p_conflict or r_conflict
            if p:
                used_po.add(p[0])
            if r:
                used_receipt.add(r[0])
            pl = p[1] if p else None
            rl = r[1] if r else None
            if pl and rl:
                if pl.sku and rl.sku and pl.sku != rl.sku:
                    conflict = "purchase order and receipt sku conflict"
                elif pl.line_id and rl.line_id and pl.line_id != rl.line_id:
                    conflict = "purchase order and receipt line_id conflict"
            iq, ip = cast(Decimal, line.quantity), cast(Decimal, line.unit_price)
            pq, pp = (
                (cast(Decimal, pl.quantity), cast(Decimal, pl.unit_price))
                if pl
                else (None, None)
            )
            rq = cast(Decimal, rl.quantity) if rl else None
            invoice_amount = iq * ip
            po_amount = pq * pp if pq is not None and pp is not None else None
            amount_delta = invoice_amount - po_amount if po_amount is not None else None
            qty_delta = rq - iq if rq is not None else None
            price_delta = ip - pp if pp is not None else None
            price_pct = (
                (price_delta / pp * 100).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_UP
                )
                if pp and price_delta is not None
                else None
            )
            pct_status: Literal["APPLICABLE", "NOT_APPLICABLE", "MISSING_EVIDENCE"] = (
                "MISSING_EVIDENCE"
                if pp is None
                else "NOT_APPLICABLE"
                if not pp
                else "APPLICABLE"
            )
            payable = (
                min(iq, pq, rq) * min(ip, pp)
                if pq is not None and rq is not None and pp is not None and not conflict
                else Decimal(0)
            )
            status: Literal[
                "MATCHED", "VARIANCE", "MISSING_EVIDENCE", "NOT_APPLICABLE"
            ] = (
                "MISSING_EVIDENCE"
                if not pl or not rl or conflict
                else "NOT_APPLICABLE"
                if not pp
                else "VARIANCE"
                if amount_delta or qty_delta or price_delta
                else "MATCHED"
            )
            results.append(
                LineMatchResult(
                    line.line_id,
                    line.sku,
                    iq,
                    ip,
                    invoice_amount,
                    pq,
                    pp,
                    po_amount,
                    rq,
                    amount_delta,
                    qty_delta,
                    price_delta,
                    price_pct,
                    pct_status,
                    payable,
                    status,
                    bool(conflict),
                    conflict,
                )
            )
        line_subtotal = sum((item.invoice_amount for item in results), Decimal(0))
        expected_header_total = line_subtotal + tax + fee + rounding
        if expected_header_total < 0:
            raise ValueError("expected header total must be nonnegative")
        invoice_total = (
            as_decimal(total) if total is not None else expected_header_total
        )
        if invoice_total < 0:
            raise ValueError("invoice total must be nonnegative")
        payable_total = sum(
            (item.eligible_payable_amount for item in results), Decimal(0)
        )
        variance = invoice_total - payable_total
        variance_pct = (
            (variance / payable_total * 100).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )
            if payable_total
            else None
        )
        return ThreeWayMatchResult(
            currency,
            results,
            invoice_total,
            payable_total,
            variance,
            variance_pct,
            any(item.evidence_status == "MISSING_EVIDENCE" for item in results),
            line_subtotal,
            expected_header_total,
            invoice_total - expected_header_total,
            invoice_total == expected_header_total,
            sum(
                (
                    abs(item.invoice_amount - item.eligible_payable_amount)
                    for item in results
                ),
                Decimal(0),
            ),
            any(
                item.evidence_status == "VARIANCE"
                or bool(item.amount_delta)
                or bool(item.received_qty_delta)
                for item in results
            ),
            max(invoice_total, line_subtotal, expected_header_total),
        )
