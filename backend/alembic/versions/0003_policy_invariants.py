"""Restore and enforce the locked high-value approval policy."""

from alembic import op

revision = "0003_policy_invariants"
down_revision = "0002_attempt_generation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The owner is subject to FORCE RLS; suspend it only inside this migration's
    # transaction so every tenant's historical row can be repaired.
    op.execute("ALTER TABLE public.tenant_policies NO FORCE ROW LEVEL SECURITY")
    op.execute("""
        UPDATE public.tenant_policies
        SET required_approvals_high_value = 2, inclusive_bounds = true,
            eligible_approver_roles = ARRAY['finance_approver']::text[],
            version = version + 1
        WHERE required_approvals_high_value IS DISTINCT FROM 2
           OR inclusive_bounds IS DISTINCT FROM true
           OR eligible_approver_roles IS DISTINCT FROM ARRAY['finance_approver']::text[]
    """)
    op.execute("ALTER TABLE public.tenant_policies FORCE ROW LEVEL SECURITY")
    for name, expression in (
        ("ck_policy_two_approvals", "required_approvals_high_value = 2"),
        ("ck_policy_inclusive_bounds", "inclusive_bounds = true"),
        (
            "ck_policy_approver_roles",
            "eligible_approver_roles = ARRAY['finance_approver']::text[]",
        ),
    ):
        op.execute(f"""
            DO $$ BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conrelid = 'public.tenant_policies'::regclass AND conname = '{name}') THEN
                    ALTER TABLE public.tenant_policies ADD CONSTRAINT {name} CHECK ({expression});
                END IF;
            END $$
        """)


def downgrade() -> None:
    for name in (
        "ck_policy_two_approvals",
        "ck_policy_inclusive_bounds",
        "ck_policy_approver_roles",
    ):
        op.execute(
            f"ALTER TABLE public.tenant_policies DROP CONSTRAINT IF EXISTS {name}"
        )
