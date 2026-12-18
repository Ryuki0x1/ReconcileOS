"""Require the current reservation protocol for new ERP intents."""

from alembic import op

revision = "0006_erp_writer_protocol"
down_revision = "0005_erp_intent_boundary"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Wait for old INSERT transactions (including their deferred owner checks)
    # before installing the new boundary. Keep the lock until DDL commits.
    op.execute("LOCK TABLE public.idempotency_records IN ACCESS EXCLUSIVE MODE")
    op.execute("ALTER TABLE public.idempotency_records ADD COLUMN erp_writer_protocol integer")
    op.execute("""
        CREATE OR REPLACE FUNCTION public.check_erp_intent_owner() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.scope = 'erp_resolution' AND (
                NEW.erp_writer_protocol IS DISTINCT FROM 1 OR NOT EXISTS (
                    SELECT 1 FROM public.erp_intent_owners AS owner
                    JOIN public.exception_cases AS cases
                      ON cases.id = owner.case_id AND cases.tenant_id = owner.tenant_id
                     AND cases.external_invoice_id = owner.external_invoice_id
                    WHERE owner.intent_id = NEW.id AND owner.tenant_id = NEW.tenant_id
                )
            ) THEN
                RAISE EXCEPTION 'ERP intent requires current writer protocol and matching owner' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION public.guard_erp_intent_identity() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.erp_writer_protocol IS DISTINCT FROM NEW.erp_writer_protocol OR
               ((OLD.scope = 'erp_resolution' OR NEW.scope = 'erp_resolution')
                AND (OLD.id IS DISTINCT FROM NEW.id OR OLD.tenant_id IS DISTINCT FROM NEW.tenant_id
                     OR OLD.scope IS DISTINCT FROM NEW.scope)) THEN
                RAISE EXCEPTION 'ERP intent identity and writer protocol are immutable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE public.idempotency_records IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        CREATE OR REPLACE FUNCTION public.check_erp_intent_owner() RETURNS trigger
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
        CREATE OR REPLACE FUNCTION public.guard_erp_intent_identity() RETURNS trigger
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
    op.execute("ALTER TABLE public.idempotency_records DROP COLUMN erp_writer_protocol")
