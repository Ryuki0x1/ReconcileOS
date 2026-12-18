"""Strict request models for the HTTP boundary."""

from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
)

from app.auth.rbac import Role


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DemoTokenRequest(StrictModel):
    tenant_slug: Literal["acme-industrial", "northstar-medtech"]
    role: Role
    actor_suffix: StrictStr | None = Field(
        default=None, min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._-]+$"
    )


class PolicyUpdate(StrictModel):
    expected_version: StrictInt = Field(ge=1)
    auto_approve_max_amount: StrictStr
    auto_approve_max_pct: StrictStr
    threshold_combination_mode: Literal["AND", "OR"]
    inclusive_bounds: StrictBool
    dual_approval_threshold_amount: StrictStr
    required_approvals_high_value: StrictInt = Field(ge=1)
    eligible_approver_roles: list[Literal["finance_approver"]] = Field(min_length=1)

    @field_validator("inclusive_bounds")
    @classmethod
    def require_inclusive(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("inclusive_bounds must be true")
        return value

    @field_validator("required_approvals_high_value")
    @classmethod
    def require_two(cls, value: int) -> int:
        if value != 2:
            raise ValueError("High-value cases require exactly two approvers")
        return value

    @field_validator("eligible_approver_roles")
    @classmethod
    def require_role(cls, value: list[str]) -> list[str]:
        if value != ["finance_approver"]:
            raise ValueError("Exactly one finance_approver role is required")
        return value
