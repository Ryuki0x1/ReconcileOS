from typing import Literal

from pydantic import BaseModel, Field


class ChaosConfig(BaseModel):
    po_number: str = Field(min_length=1)
    fail_503_count: int = Field(default=0, ge=0)
    schema_version: Literal["v1", "v2"] = "v2"
    reset: bool = False
    owner_token: str = Field(default="legacy", min_length=1, max_length=128)
    ttl_seconds: int = Field(default=300, ge=1, le=900)


class Resolution(BaseModel):
    tenant_id: str = Field(min_length=1)
    decision: str = Field(min_length=1)
    payable_amount: str = Field(pattern=r"^\d+(\.\d+)?$")
    currency: str = Field(min_length=3, max_length=3)
    note: str
