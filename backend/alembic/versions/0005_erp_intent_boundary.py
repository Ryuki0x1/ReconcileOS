"""Require ownership for newly inserted ERP intents."""

from alembic import op

revision = "0005_erp_intent_boundary"
down_revision = "0004_erp_intent_owners"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.check_erp_intent_owner() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.scope = 'erp_resolution' AND NOT EXISTS (
                SELECT 1 FROM public.erp_intent_owners AS owner
                JOIN public.exception_cases AS cases
                  ON cases.id = owner.case_id AND cases.tenant_id = owner.tenant_id
                 AND cases.external_invoice_id = owner.external_invoice_id
                WHERE owner.intent_id = NEW.id AND owner.tenant_id = NEW.tenant_id
            ) THEN
                RAISE EXCEPTION 'ERP intent requires a matching owner' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER erp_intent_owner_required
        AFTER INSERT ON public.idempotency_records DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION public.check_erp_intent_owner()
    """)
    op.execute("REVOKE ALL ON FUNCTION public.check_erp_intent_owner() FROM PUBLIC")
    op.execute("""
        CREATE FUNCTION public.guard_erp_intent_identity() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF (OLD.scope = 'erp_resolution' OR NEW.scope = 'erp_resolution')
               AND (OLD.id IS DISTINCT FROM NEW.id OR OLD.tenant_id IS DISTINCT FROM NEW.tenant_id
                    OR OLD.scope IS DISTINCT FROM NEW.scope) THEN
                RAISE EXCEPTION 'ERP intent identity is immutable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER erp_intent_identity_immutable BEFORE UPDATE ON public.idempotency_records
        FOR EACH ROW EXECUTE FUNCTION public.guard_erp_intent_identity()
    """)
    op.execute("REVOKE ALL ON FUNCTION public.guard_erp_intent_identity() FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP TRIGGER erp_intent_identity_immutable ON public.idempotency_records")
    op.execute("DROP FUNCTION public.guard_erp_intent_identity()")
    op.execute("DROP TRIGGER erp_intent_owner_required ON public.idempotency_records")
    op.execute("DROP FUNCTION public.check_erp_intent_owner()")
