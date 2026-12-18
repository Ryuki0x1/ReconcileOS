from typing import Any

# Decimal values are deliberately stored as strings, not binary floats.
_DATA = [
    ("ACME", "1001", "Acme Industrial", "Apex Components", "APX-100", "100", "10.00", "100"),
    ("ACME", "2002", "Acme Industrial", "Summit Fasteners", "SUM-200", "100", "12.00", "100"),
    ("ACME", "3003", "Acme Industrial", "Forge Supply", "FRG-300", "100", "8.00", "75"),
    ("ACME", "4004", "Acme Industrial", "Apex Components", "APX-400", "20", "15.00", "20"),
    ("ACME", "5005", "Acme Industrial", "Legacy Parts Co", "LEG-500", "100", "12.50", "100"),
    ("ACME", "6006", "Acme Industrial", "Titan Machines", "TTN-600", "1", "14500.00", "1"),
    ("NSTAR", "1001", "Northstar MedTech", "Medline Instruments", "MED-101", "30", "25.00", "30"),
    ("NSTAR", "2002", "Northstar MedTech", "Sterile Systems", "STR-202", "40", "18.00", "40"),
    ("NSTAR", "3003", "Northstar MedTech", "Precision Labs", "PRC-303", "50", "32.00", "35"),
]
PURCHASE_ORDERS: dict[str, dict[str, Any]] = {}
RECEIPTS: dict[str, dict[str, Any]] = {}
for code, number, tenant, vendor, sku, qty, price, received in _DATA:
    po_number = f"PO-{code}-{number}"
    PURCHASE_ORDERS[po_number] = {
        "po_number": po_number, "tenant_id": code.lower(), "tenant_name": tenant,
        "vendor_code": "V-APX-100" if vendor == "Apex Components" else f"V-{sku}", "vendor_name": vendor, "currency": "USD",
        "items": [{"line_number": 1, "sku": sku, "quantity": qty, "unit_price": price}],
    }
    RECEIPTS[po_number] = {"po_number": po_number, "tenant_id": code.lower(),
                           "items": [{"line_number": 1, "sku": sku, "received_quantity": received}]}
