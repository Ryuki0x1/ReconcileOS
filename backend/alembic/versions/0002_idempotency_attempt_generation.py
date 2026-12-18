from alembic import op

revision = "0002_attempt_generation"
down_revision = "0001_initial_schema_rls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$
        DECLARE
            col_type text;
            has_nonneg_check boolean;
        BEGIN
            SELECT format_type(a.atttypid, a.atttypmod) INTO col_type
            FROM pg_attribute a
            JOIN pg_class c ON c.oid = a.attrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relname = 'idempotency_records'
              AND a.attname = 'attempt_generation' AND NOT a.attisdropped;

            IF col_type IS NULL THEN
                ALTER TABLE public.idempotency_records
                    ADD COLUMN attempt_generation INTEGER NOT NULL DEFAULT 1;
            ELSIF col_type <> 'integer' THEN
                RAISE EXCEPTION 'idempotency_records.attempt_generation has unexpected type: %', col_type;
            ELSE
                UPDATE public.idempotency_records
                SET attempt_generation = 1
                WHERE attempt_generation IS NULL;
                IF EXISTS (
                    SELECT 1 FROM public.idempotency_records WHERE attempt_generation < 1
                ) THEN
                    RAISE EXCEPTION 'idempotency_records.attempt_generation contains values < 1';
                END IF;
                ALTER TABLE public.idempotency_records
                    ALTER COLUMN attempt_generation SET DEFAULT 1,
                    ALTER COLUMN attempt_generation SET NOT NULL;
            END IF;

            SELECT EXISTS (
                SELECT 1 FROM pg_constraint con
                JOIN pg_class c ON c.oid = con.conrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = 'idempotency_records'
                  AND con.conname = 'ck_idempotency_records_attempt_generation_positive'
            ) INTO has_nonneg_check;

            IF NOT has_nonneg_check THEN
                ALTER TABLE public.idempotency_records
                    ADD CONSTRAINT ck_idempotency_records_attempt_generation_positive
                    CHECK (attempt_generation >= 1);
            END IF;
        END $$;
    """)
    op.execute(
        "REVOKE ALL ON public.alembic_version FROM PUBLIC, reconcileos_app, reconcileos_checkpoint"
    )
    op.execute("GRANT SELECT ON public.alembic_version TO reconcileos_app")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON public.alembic_version FROM reconcileos_app")
    op.execute(
        "ALTER TABLE public.idempotency_records DROP CONSTRAINT IF EXISTS ck_idempotency_records_attempt_generation_positive"
    )
    op.execute(
        "ALTER TABLE public.idempotency_records DROP COLUMN IF EXISTS attempt_generation"
    )
