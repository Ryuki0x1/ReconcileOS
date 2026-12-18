from uuid import UUID as PyUUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, registry

metadata = MetaData()
uid = UUID(as_uuid=True)


def tenant_column() -> Column:  # type: ignore[type-arg]
    return Column("tenant_id", uid, ForeignKey("tenants.id"), nullable=False)


def timestamps() -> list[Column]:  # type: ignore[type-arg]
    return [
        Column(
            "created_at",
            DateTime(timezone=True),
            nullable=False,
            server_default=text("now()"),
        ),
        Column(
            "updated_at",
            DateTime(timezone=True),
            nullable=False,
            server_default=text("now()"),
        ),
    ]


protocol_installation = Table(
    "protocol_installation",
    metadata,
    Column("singleton", Boolean, primary_key=True),
    Column("epoch", uid, nullable=False),
    CheckConstraint("singleton = true", name="ck_protocol_installation_singleton"),
)


tenants = Table(
    "tenants",
    metadata,
    Column("id", uid, primary_key=True),
    Column("slug", Text, nullable=False, unique=True),
    Column("short_code", Text, nullable=False, unique=True),
    Column("name", Text, nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    ),
)
tenant_policies = Table(
    "tenant_policies",
    metadata,
    Column("id", uid, primary_key=True),
    tenant_column(),
    Column("version", Integer, nullable=False),
    Column("auto_approve_max_amount", Numeric(18, 4), nullable=False),
    Column("auto_approve_max_pct", Numeric(7, 4), nullable=False),
    Column("threshold_combination_mode", Text, nullable=False),
    Column("inclusive_bounds", Boolean, nullable=False, server_default=text("true")),
    Column("dual_approval_threshold_amount", Numeric(18, 4), nullable=False),
    Column(
        "required_approvals_high_value",
        Integer,
        nullable=False,
        server_default=text("2"),
    ),
    Column("eligible_approver_roles", ARRAY(Text), nullable=False),
    Column("updated_by", Text, nullable=False),
    Column(
        "updated_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    ),
    UniqueConstraint("tenant_id"),
    CheckConstraint("threshold_combination_mode IN ('AND', 'OR')"),
    CheckConstraint(
        "required_approvals_high_value = 2", name="ck_policy_two_approvals"
    ),
    CheckConstraint("inclusive_bounds = true", name="ck_policy_inclusive_bounds"),
    CheckConstraint(
        "eligible_approver_roles = ARRAY['finance_approver']::text[]",
        name="ck_policy_approver_roles",
    ),
)
contracts = Table(
    "contracts",
    metadata,
    Column("id", uid, primary_key=True),
    tenant_column(),
    Column("vendor_name", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("version", Text, nullable=False),
    Column("effective_date", Date, nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    ),
    UniqueConstraint("tenant_id", "id"),
)
contract_chunks = Table(
    "contract_chunks",
    metadata,
    Column("id", uid, primary_key=True),
    tenant_column(),
    Column("contract_id", uid, nullable=False),
    Column("section", Text, nullable=False),
    Column("clause_id", Text, nullable=False),
    Column("page_number", Integer, nullable=False),
    Column("char_start", Integer, nullable=False),
    Column("char_end", Integer, nullable=False),
    Column("content", Text, nullable=False),
    Column(
        "search_tsv",
        TSVECTOR,
        Computed("to_tsvector('english'::regconfig, content)", persisted=True),
    ),
    Column("embedding", Vector(384)),
    ForeignKeyConstraint(
        ["tenant_id", "contract_id"], ["contracts.tenant_id", "contracts.id"]
    ),
)
Index(
    "ix_contract_chunks_embedding_hnsw",
    contract_chunks.c.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
)
Index(
    "ix_contract_chunks_search_tsv",
    contract_chunks.c.search_tsv,
    postgresql_using="gin",
)
Index(
    "ix_contract_chunks_tenant_contract",
    contract_chunks.c.tenant_id,
    contract_chunks.c.contract_id,
)
exception_cases = Table(
    "exception_cases",
    metadata,
    Column("id", uid, primary_key=True),
    tenant_column(),
    Column("external_invoice_id", Text, nullable=False),
    Column("vendor_name", Text, nullable=False),
    Column("po_number", Text),
    Column("currency", String(3), nullable=False),
    Column("invoice_total", Numeric(18, 4), nullable=False),
    Column("matched_payable_total", Numeric(18, 4)),
    Column("variance_amount", Numeric(18, 4)),
    Column("variance_pct", Numeric(9, 4)),
    Column("status", Text, nullable=False),
    Column("pause_reason", Text),
    Column("policy_version", Integer, nullable=False),
    Column("checkpoint_version", Integer, nullable=False, server_default=text("1")),
    Column("workflow_thread_id", Text, nullable=False),
    Column("injection_status", Text, nullable=False),
    Column("detector_reason", Text),
    Column("required_approvals", Integer, nullable=False, server_default=text("1")),
    Column("approvals_json", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("ledger_json", JSONB, nullable=False),
    Column("citations_json", JSONB, nullable=False),
    Column("email_json", JSONB),
    Column("timeline_json", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("sla_deadline_at", DateTime(timezone=True)),
    Column(
        "synthetic_demo_data", Boolean, nullable=False, server_default=text("false")
    ),
    Column("llm_provider", Text, nullable=False),
    *timestamps(),
    UniqueConstraint("tenant_id", "external_invoice_id"),
)
idempotency_records = Table(
    "idempotency_records",
    metadata,
    Column("id", uid, primary_key=True),
    tenant_column(),
    Column("scope", Text, nullable=False),
    Column("idempotency_key", Text, nullable=False),
    Column("request_hash", Text, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("attempt_generation", Integer, nullable=False, server_default="1"),
    Column("erp_writer_protocol", Integer),
    Column("erp_posting_id", Text),
    Column("response_json", JSONB),
    *timestamps(),
    UniqueConstraint("tenant_id", "scope", "idempotency_key"),
    CheckConstraint(
        "outcome IN ('IN_FLIGHT','ACCEPTED','REPLAY_IGNORED','FAILED','UNKNOWN')"
    ),
    CheckConstraint(
        "attempt_generation >= 1",
        name="ck_idempotency_records_attempt_generation_positive",
    ),
)
erp_intent_owners = Table(
    "erp_intent_owners",
    metadata,
    Column("intent_id", uid, ForeignKey("idempotency_records.id"), primary_key=True),
    tenant_column(),
    Column("case_id", uid, ForeignKey("exception_cases.id"), nullable=False),
    Column("external_invoice_id", Text, nullable=False),
)
Index("ix_erp_intent_owners_case", erp_intent_owners.c.tenant_id, erp_intent_owners.c.case_id)
audit_events = Table(
    "audit_events",
    metadata,
    Column("seq_id", BigInteger, primary_key=True, autoincrement=True),
    Column("event_id", uid, nullable=False, unique=True),
    tenant_column(),
    Column("case_id", uid),
    Column("actor_sub", Text, nullable=False),
    Column("actor_role", Text, nullable=False),
    Column("action", Text, nullable=False),
    Column("reason", Text, nullable=False),
    Column("before_state", JSONB),
    Column("after_state", JSONB),
    Column("policy_version", Integer),
    Column("checkpoint_ref", Text),
    Column("idempotency_key", Text),
    Column("erp_posting_id", Text),
    Column("prev_hash", Text, nullable=False),
    Column("event_hash", Text, nullable=False),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    ),
)
eval_runs = Table(
    "eval_runs",
    metadata,
    Column("id", uid, primary_key=True),
    Column("tenant_id", uid, ForeignKey("tenants.id")),
    Column("run_type", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("provider", Text, nullable=False),
    Column("code_revision", Text, nullable=False),
    Column("policy_version", Integer, nullable=False),
    Column("dataset_version", Text, nullable=False),
    Column("passed", Integer, nullable=False),
    Column("total", Integer, nullable=False),
    Column("unsafe_eligible_cases", Integer, nullable=False),
    Column("false_approvals", Integer, nullable=False),
    Column("details_json", JSONB, nullable=False),
    Column("completed_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("run_type IN ('GOLDEN_EVAL','RLS_VERIFICATION')"),
)


# The metadata is shared by the ORM classes; migrations are frozen separately.
mapper_registry = registry(metadata=metadata)


@mapper_registry.mapped
class ProtocolInstallation:
    __table__ = protocol_installation
    singleton: Mapped[bool]
    epoch: Mapped[PyUUID]


@mapper_registry.mapped
class Tenant:
    __table__ = tenants


@mapper_registry.mapped
class TenantPolicy:
    __table__ = tenant_policies


@mapper_registry.mapped
class Contract:
    __table__ = contracts


@mapper_registry.mapped
class ContractChunk:
    __table__ = contract_chunks


@mapper_registry.mapped
class ExceptionCase:
    __table__ = exception_cases


@mapper_registry.mapped
class IdempotencyRecord:
    __table__ = idempotency_records


@mapper_registry.mapped
class AuditEvent:
    __table__ = audit_events


@mapper_registry.mapped
class EvalRun:
    __table__ = eval_runs
