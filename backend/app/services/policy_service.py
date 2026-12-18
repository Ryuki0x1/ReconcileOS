"""Policy persistence with optimistic concurrency and atomic audit."""

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import tenant_policies
from app.db.session import tenant_session
from app.services.audit_service import _row_dict, append_audit_event


class PolicyVersionConflictError(Exception):
    def __init__(self, current_version: int, policy: dict[str, Any]) -> None:
        self.current_version, self.policy = current_version, policy
        super().__init__(
            f"Policy version conflict; current version is {current_version}"
        )


class PolicyValidationError(ValueError):
    pass


def _amount(value: str, *, precision: int) -> Decimal:
    if not isinstance(value, str):
        raise PolicyValidationError("Policy amounts must be decimal strings")
    try:
        result = Decimal(value)
        if (
            not result.is_finite()
            or result < 0
            or result >= Decimal(10) ** (precision - 4)
        ):
            raise PolicyValidationError("Policy amount is out of range")
        if cast(int, result.as_tuple().exponent) < -4:
            raise PolicyValidationError(
                "Policy amounts allow at most four decimal places"
            )
        return result
    except InvalidOperation as exc:
        raise PolicyValidationError("Invalid policy amount") from exc


def _policy(row: Any) -> dict[str, Any]:
    return {**_row_dict(row), "paused_cases_reevaluation": "on_resume_only"}


async def get_tenant_policy(
    tenant_id: UUID | str,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    tid = UUID(str(tenant_id))
    async with tenant_session(tid, session_factory=session_factory) as session:
        row = (
            (
                await session.execute(
                    select(tenant_policies).where(tenant_policies.c.tenant_id == tid)
                )
            )
            .mappings()
            .one()
        )
        return _policy(row)


async def update_tenant_policy(
    tenant_id: UUID | str,
    *,
    expected_version: int,
    auto_approve_max_amount: str,
    auto_approve_max_pct: str,
    threshold_combination_mode: str,
    inclusive_bounds: bool,
    dual_approval_threshold_amount: str,
    required_approvals_high_value: int,
    eligible_approver_roles: list[str],
    actor_sub: str,
    actor_role: str,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any]:
    amount = _amount(auto_approve_max_amount, precision=18)
    pct = _amount(auto_approve_max_pct, precision=7)
    dual = _amount(dual_approval_threshold_amount, precision=18)
    if threshold_combination_mode not in ("AND", "OR"):
        raise PolicyValidationError("Invalid threshold combination mode")
    if inclusive_bounds is not True:
        raise PolicyValidationError("inclusive_bounds must be true")
    if (
        isinstance(required_approvals_high_value, bool)
        or not isinstance(required_approvals_high_value, int)
        or required_approvals_high_value != 2
    ):
        raise PolicyValidationError("Exactly two approvals are required")
    if not isinstance(eligible_approver_roles, list) or eligible_approver_roles != [
        "finance_approver"
    ]:
        raise PolicyValidationError(
            "Eligible roles must have financial approval capability"
        )
    tid = UUID(str(tenant_id))
    async with tenant_session(tid, session_factory=session_factory) as session:
        row = (
            (
                await session.execute(
                    select(tenant_policies)
                    .where(tenant_policies.c.tenant_id == tid)
                    .with_for_update()
                )
            )
            .mappings()
            .one()
        )
        before = _policy(row)
        if row["version"] != expected_version:
            raise PolicyVersionConflictError(row["version"], before)
        updated = (
            (
                await session.execute(
                    update(tenant_policies)
                    .where(
                        tenant_policies.c.tenant_id == tid,
                        tenant_policies.c.version == expected_version,
                    )
                    .values(
                        version=expected_version + 1,
                        auto_approve_max_amount=amount,
                        auto_approve_max_pct=pct,
                        threshold_combination_mode=threshold_combination_mode,
                        inclusive_bounds=inclusive_bounds,
                        dual_approval_threshold_amount=dual,
                        required_approvals_high_value=required_approvals_high_value,
                        eligible_approver_roles=eligible_approver_roles,
                        updated_by=actor_sub,
                        updated_at=datetime.now(UTC),
                    )
                    .returning(tenant_policies)
                )
            )
            .mappings()
            .one()
        )
        after = _policy(updated)
        await append_audit_event(
            session,
            tenant_id=tid,
            case_id=None,
            actor_sub=actor_sub,
            actor_role=actor_role,
            action="POLICY_UPDATED",
            reason="Tenant policy updated",
            before_state=before,
            after_state=after,
            policy_version=expected_version + 1,
        )
        return after
