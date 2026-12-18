"""Server-assigned provenance for invoice supplier evidence."""

from enum import Enum
from typing import Any


class WebhookOrigin(str, Enum):
    BEARER = "bearer"
    SIGNED = "signed"
    ATTESTED_SIGNED = "attested_signed"
    INTERNAL_DEMO = "internal_demo"


def trusted_supplier_evidence(value: Any) -> bool:
    """Require both canonical supplier equality and an authorized evidence source."""
    return (value.get("supplier_evidence_verified") is True
            and value.get("supplier_mismatch") is not True
            and value.get("supplier_origin") in (
                WebhookOrigin.ATTESTED_SIGNED.value, WebhookOrigin.INTERNAL_DEMO.value
            ))
