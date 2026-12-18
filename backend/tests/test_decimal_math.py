from decimal import Decimal
from unittest import TestCase

from app.domain.decimal_math import (
    GoodsReceipt,
    GoodsReceiptLine,
    Invoice,
    InvoiceLine,
    MixedCurrencyError,
    PurchaseOrder,
    PurchaseOrderLine,
    compute_three_way_match,
    to_decimal_str,
)


def example(received="100", po_price="12.00", currency="USD"):
    return compute_three_way_match(
        "USD",
        [InvoiceLine("L-01", "widget", "100", "12.50", "USD")],
        [PurchaseOrderLine("L-01", "widget", "100", po_price, currency)],
        None
        if received is None
        else [GoodsReceiptLine("L-01", "widget", received, "USD")],
    )


def test_invoice_price_variance():
    result = example()
    assert to_decimal_str(result.lines[0].amount_delta) == "50.0000"
    assert to_decimal_str(result.lines[0].unit_price_pct_delta) == "4.1667"
    assert to_decimal_str(result.variance_amount) == "50.0000"
    assert result.variance_pct == Decimal("4.1667")


def test_partial_delivery_and_missing_evidence():
    partial = example("75")
    assert partial.matched_payable_total == Decimal("900.00")
    assert partial.variance_amount == Decimal("350.00")
    assert partial.lines[0].received_qty_delta == Decimal(-25)
    missing = example(None)
    assert (
        missing.has_missing_evidence
        and missing.lines[0].evidence_status == "MISSING_EVIDENCE"
    )
    assert missing.lines[0].receipt_qty is None


def test_zero_baseline_currency_and_input_validation():
    zero = example(po_price="0")
    assert zero.lines[0].unit_price_pct_delta is None
    assert zero.lines[0].unit_price_pct_status == "NOT_APPLICABLE"
    assert zero.variance_pct is None
    with TestCase().assertRaises(MixedCurrencyError):
        example(currency="EUR")
    with TestCase().assertRaises(MixedCurrencyError):
        compute_three_way_match(
            Invoice("USD", [InvoiceLine("a", "s", 1, 1, "USD")]),
            po=PurchaseOrder("EUR", []),
            receipt=GoodsReceipt("USD", []),
        )
    with TestCase().assertRaises(TypeError):
        InvoiceLine("a", "s", 1, 1.2, "USD")
    assert to_decimal_str(Decimal("1.23445")) == "1.2345"


def test_unmatched_and_ambiguous_evidence_cannot_double_count():
    inv = [InvoiceLine("1", "s", 1, 10, "USD"), InvoiceLine("2", "s", 1, 10, "USD")]
    po = [PurchaseOrderLine("1", "s", 1, 10, "USD")]
    receipt = [GoodsReceiptLine("1", "s", 1, "USD")]
    result = compute_three_way_match("USD", inv, po, receipt)
    assert result.has_missing_evidence and result.matched_payable_total == 10
    with TestCase().assertRaises(ValueError):
        compute_three_way_match(
            "USD",
            [InvoiceLine("x", "s", 1, 1, "USD")],
            [
                PurchaseOrderLine("x", "s", 1, 1, "USD"),
                PurchaseOrderLine("x", "s", 1, 1, "USD"),
            ],
            receipt,
        )


def test_header_components_and_identifier_conflicts():
    invoice = Invoice(
        "USD",
        [InvoiceLine("1", "sku", 1, 100, "USD")],
        total="112.50",
        tax_amount="10",
        fee_amount="2",
        rounding_adjustment="0.50",
    )
    po = [PurchaseOrderLine("1", "sku", 1, 100, "USD")]
    receipt = [GoodsReceiptLine("1", "sku", 1, "USD")]
    result = compute_three_way_match(invoice, po=po, receipt=receipt)
    assert result.header_reconciled and result.line_subtotal == Decimal(100)
    assert result.expected_header_total == Decimal("112.50")
    assert (
        result.header_reconciliation_delta == 0
        and result.exposure_amount == Decimal("112.50")
    )
    for bad in (
        GoodsReceiptLine("1", "different", 1, "USD"),
        GoodsReceiptLine("other", "sku", 1, "USD"),
    ):
        conflict = compute_three_way_match(invoice, po=po, receipt=[bad])
        assert conflict.has_missing_evidence
        assert conflict.lines[0].identifier_conflict
        assert conflict.lines[0].conflict_reason
        assert conflict.lines[0].evidence_status == "MISSING_EVIDENCE"
    for kwargs in (
        {"tax_amount": "-1"},
        {"fee_amount": "-1"},
        {"rounding_adjustment": "1.01"},
        {"tax_amount": "NaN"},
        {"fee_amount": 1.2},
    ):
        with TestCase().assertRaises((ValueError, TypeError)):
            Invoice("USD", invoice.lines, **kwargs)


def test_po_receipt_cross_evidence_identifier_conflicts():
    cases = (
        (
            InvoiceLine("L-1", "", 1, 10, "USD"),
            PurchaseOrderLine("L-1", "SKU-A", 1, 10, "USD"),
            GoodsReceiptLine("L-1", "SKU-B", 1, "USD"),
        ),
        (
            InvoiceLine("", "SKU-1", 1, 10, "USD"),
            PurchaseOrderLine("L-1", "SKU-1", 1, 10, "USD"),
            GoodsReceiptLine("L-2", "SKU-1", 1, "USD"),
        ),
    )
    for invoice_line, po_line, receipt_line in cases:
        result = compute_three_way_match(
            "USD", [invoice_line], [po_line], [receipt_line]
        )
        line = result.lines[0]
        assert result.has_missing_evidence
        assert line.evidence_status == "MISSING_EVIDENCE"
        assert line.identifier_conflict and line.conflict_reason
        assert line.eligible_payable_amount == Decimal(0)
        assert result.matched_payable_total == Decimal(0)
