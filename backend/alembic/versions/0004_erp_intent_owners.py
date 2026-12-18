"""Record the case owning newly created ERP intents without guessing legacy owners."""

from alembic import op

revision = "0004_erp_intent_owners"
down_revision = "0003_policy_invariants"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.erp_intent_owners (
            intent_id uuid PRIMARY KEY REFERENCES public.idempotency_records(id),
            tenant_id uuid NOT NULL REFERENCES public.tenants(id),
            case_id uuid NOT NULL REFERENCES public.exception_cases(id),
            external_invoice_id text NOT NULL
        )
    """)
    op.execute("CREATE INDEX ix_erp_intent_owners_case ON public.erp_intent_owners (tenant_id, case_id)")
    op.execute("ALTER TABLE public.erp_intent_owners ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.erp_intent_owners FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY erp_intent_owners_tenant_scope ON public.erp_intent_owners
        FOR ALL TO reconcileos_app
        USING (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
        WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant_id', true), '')::uuid)
    """)
    op.execute("GRANT SELECT, INSERT ON public.erp_intent_owners TO reconcileos_app")


def downgrade() -> None:
    op.execute("DROP TABLE public.erp_intent_owners")
