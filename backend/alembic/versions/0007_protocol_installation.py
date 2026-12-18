"""Create the migration-owned ERP protocol installation epoch."""

from alembic import op

revision = "0007_protocol_installation"
down_revision = "0006_erp_writer_protocol"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("LOCK TABLE public.idempotency_records IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        CREATE TABLE public.protocol_installation (
            singleton boolean PRIMARY KEY,
            epoch uuid NOT NULL,
            CONSTRAINT ck_protocol_installation_singleton CHECK (singleton = true)
        )
    """)
    op.execute("INSERT INTO public.protocol_installation VALUES (true, gen_random_uuid())")
    op.execute("REVOKE ALL ON public.protocol_installation FROM PUBLIC, reconcileos_app, reconcileos_checkpoint")
    op.execute("GRANT SELECT ON public.protocol_installation TO reconcileos_app")


def downgrade() -> None:
    op.execute("LOCK TABLE public.idempotency_records IN ACCESS EXCLUSIVE MODE")
    op.execute("DROP TABLE public.protocol_installation")
