"""Idempotent demo tenants, policies and vendor contract clauses."""

import asyncio
import math
from datetime import date
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.db.session import tenant_session
from app.integrations.embeddings import EmbeddingProvider, get_embedding_provider

_DEMOS = (
    (
        "acme-industrial",
        "ACME",
        "Acme Industrial",
        (
            "Apex Components",
            "Summit Fasteners",
            "Forge Supply",
            "Legacy Parts Co",
            "Titan Machines",
        ),
    ),
    (
        "northstar-medtech",
        "NSTAR",
        "Northstar MedTech",
        ("Medline Instruments", "Sterile Systems", "Precision Labs"),
    ),
)
_CLAUSES = (
    (
        "Pricing",
        "PRICE-1",
        "The purchase order specifies agreed unit prices. Tier-2 quantity pricing adjustments above the PO unit price must be confirmed against the applicable order and receive finance approval before payment.",
    ),
    (
        "Delivery",
        "DELIVERY-1",
        "Invoices are payable only for goods received and accepted. Partial deliveries may be short paid for the accepted quantity.",
    ),
    (
        "Disputes",
        "DISPUTE-1",
        "Report invoice discrepancies promptly and request a credit memo for overcharges. Disputed amounts require finance review.",
    ),
)


def _id(*parts: str) -> UUID:
    return uuid5(NAMESPACE_URL, "reconcileos-demo:" + ":".join(parts))


async def seed_demo_data(
    *,
    migrator_url: str | None = None,
    app_session_factory: async_sessionmaker[AsyncSession] | None = None,
    embedding_provider: EmbeddingProvider | None = None,
) -> dict[str, Any]:
    settings = None
    if migrator_url is None or embedding_provider is None:
        settings = get_settings()
    url = migrator_url if migrator_url is not None else settings.database_url_migrator  # type: ignore[union-attr]
    if not url:
        raise ValueError("A migrator database URL is required")
    provider = embedding_provider or get_embedding_provider(settings)
    try:
        vectors = await provider.embed_texts([clause[2] for clause in _CLAUSES])
    finally:
        if embedding_provider is None:
            close = getattr(provider, "aclose", None)
            if close is not None:
                await close()
    if len(vectors) != len(_CLAUSES):
        raise ValueError("Embedding provider returned the wrong number of vectors")
    engine = create_async_engine(url)
    tenant_ids: dict[str, UUID] = {}
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SET ROLE reconcileos_owner"))
            for slug, code, name, _ in _DEMOS:
                result = await conn.execute(
                    text("""
                    INSERT INTO public.tenants (id, slug, short_code, name)
                    VALUES (:id, :slug, :code, :name)
                    ON CONFLICT (slug) DO UPDATE SET short_code = EXCLUDED.short_code, name = EXCLUDED.name
                    RETURNING id
                """),
                    {"id": _id(slug), "slug": slug, "code": code, "name": name},
                )
                tenant_ids[slug] = result.scalar_one()
    finally:
        await engine.dispose()
    for slug, _code, _name, vendors in _DEMOS:
        tid = tenant_ids[slug]
        async with tenant_session(tid, session_factory=app_session_factory) as session:
            await session.execute(
                text("""
                INSERT INTO public.tenant_policies
                  (id, tenant_id, version, auto_approve_max_amount, auto_approve_max_pct,
                   threshold_combination_mode, inclusive_bounds, dual_approval_threshold_amount,
                   required_approvals_high_value, eligible_approver_roles, updated_by)
                VALUES (:id, :tid, 1, 100, 2, 'AND', true, 10000, 2, ARRAY['finance_approver'], 'demo-seed')
                ON CONFLICT (tenant_id) DO NOTHING
            """),
                {"id": _id(slug, "policy"), "tid": tid},
            )
            for vendor in vendors:
                cid = _id(slug, vendor, "contract")
                await session.execute(
                    text("""
                    INSERT INTO public.contracts (id, tenant_id, vendor_name, title, version, effective_date)
                    VALUES (:id, :tid, :vendor, :title, '1.0', :effective_date)
                    ON CONFLICT (id) DO UPDATE SET vendor_name = EXCLUDED.vendor_name,
                        title = EXCLUDED.title, version = EXCLUDED.version,
                        effective_date = EXCLUDED.effective_date
                """),
                    {
                        "id": cid,
                        "tid": tid,
                        "vendor": vendor,
                        "title": f"{vendor} supply agreement",
                        "effective_date": date(2025, 1, 1),
                    },
                )
                offset = 0
                for (section, clause_id, content), vector in zip(
                    _CLAUSES, vectors, strict=True
                ):
                    if (
                        len(vector) != 384
                        or not any(vector)
                        or not all(math.isfinite(item) for item in vector)
                    ):
                        raise ValueError("Invalid contract embedding")
                    vec = "[" + ",".join(str(item) for item in vector) + "]"
                    await session.execute(
                        text("""
                        INSERT INTO public.contract_chunks
                        (id, tenant_id, contract_id, section, clause_id, page_number, char_start, char_end, content, embedding)
                        VALUES (:id, :tid, :cid, :section, :clause, :page, :start, :end, :content, CAST(:vec AS vector))
                        ON CONFLICT (id) DO UPDATE SET section = EXCLUDED.section, clause_id = EXCLUDED.clause_id,
                            page_number = EXCLUDED.page_number, char_start = EXCLUDED.char_start,
                            char_end = EXCLUDED.char_end, content = EXCLUDED.content, embedding = EXCLUDED.embedding
                    """),
                        {
                            "id": _id(slug, vendor, clause_id),
                            "tid": tid,
                            "cid": cid,
                            "section": section,
                            "clause": clause_id,
                            "page": 1,
                            "start": offset,
                            "end": offset + len(content),
                            "content": content,
                            "vec": vec,
                        },
                    )
                    offset += len(content) + 1
    return {
        "tenants": {slug: str(tid) for slug, tid in tenant_ids.items()},
        "contracts": sum(len(demo[3]) for demo in _DEMOS),
        "chunks": sum(len(demo[3]) for demo in _DEMOS) * len(_CLAUSES),
    }


if __name__ == "__main__":
    print(asyncio.run(seed_demo_data()))
