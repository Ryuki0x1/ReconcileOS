"""RLS-scoped vector and full-text search with reciprocal rank fusion."""

import math
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.session import tenant_session
from app.domain.decimal_math import to_decimal_str
from app.domain.injection_scanner import InjectionStatus, scan_untrusted_text
from app.integrations.embeddings import (
    EMBEDDING_DIM,
    EmbeddingProvider,
    get_embedding_provider,
)


async def retrieve_contract_clauses(
    tenant_id: UUID | str,
    *,
    query_text: str,
    vendor_name: str | None = None,
    top_k: int = 5,
    embedding_provider: EmbeddingProvider | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> list[dict[str, Any]]:
    if not query_text.strip():
        return []
    if scan_untrusted_text(query_text).status != InjectionStatus.CLEAN:
        raise ValueError("Unsafe or unscannable retrieval query")
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError("top_k must be a positive integer")
    tid = str(UUID(str(tenant_id)))
    vectors = await (embedding_provider or get_embedding_provider()).embed_texts(
        [query_text]
    )
    if (
        len(vectors) != 1
        or len(vectors[0]) != EMBEDDING_DIM
        or not all(math.isfinite(v) for v in vectors[0])
        or not any(vectors[0])
    ):
        raise ValueError("Invalid query embedding")
    vec = "[" + ",".join(str(v) for v in vectors[0]) + "]"
    async with tenant_session(tid, session_factory=session_factory) as session:
        result = await session.execute(
            text("""
            WITH vector_candidates AS MATERIALIZED (
                SELECT cc.id, cc.embedding <=> CAST(:vec AS vector) AS distance
                FROM public.contract_chunks cc
                JOIN public.contracts c ON c.id = cc.contract_id AND c.tenant_id = cc.tenant_id
                WHERE cc.tenant_id = CAST(:tid AS uuid) AND cc.embedding IS NOT NULL
                  AND (CAST(:vendor AS text) IS NULL OR c.vendor_name = :vendor)
                ORDER BY cc.embedding <=> CAST(:vec AS vector)
                LIMIT :candidate_limit
            ), vr AS (
                SELECT id, row_number() OVER (ORDER BY distance, id) AS rank
                FROM vector_candidates
            ), lexical_candidates AS MATERIALIZED (
                SELECT cc.id, ts_rank_cd(cc.search_tsv, plainto_tsquery('english', :query)) AS score
                FROM public.contract_chunks cc
                JOIN public.contracts c ON c.id = cc.contract_id AND c.tenant_id = cc.tenant_id
                WHERE cc.tenant_id = CAST(:tid AS uuid)
                  AND (CAST(:vendor AS text) IS NULL OR c.vendor_name = :vendor)
                  AND cc.search_tsv @@ plainto_tsquery('english', :query)
                ORDER BY score DESC, cc.id LIMIT :candidate_limit
            ), fr AS (
                SELECT id, row_number() OVER (ORDER BY score DESC, id) AS rank
                FROM lexical_candidates
            ), fused AS (
                SELECT COALESCE(vr.id, fr.id) AS id,
                    COALESCE(1.0 / (60 + vr.rank), 0) + COALESCE(1.0 / (60 + fr.rank), 0) AS score
                FROM vr FULL OUTER JOIN fr ON vr.id = fr.id
            )
            SELECT c.title AS contract_title, c.version AS contract_version,
                   cc.tenant_id, c.vendor_name, cc.section, cc.clause_id,
                   cc.page_number, cc.char_start, cc.char_end, cc.content AS quoted_span,
                   1 - (cc.embedding <=> CAST(:vec AS vector)) AS similarity_score
            FROM fused JOIN public.contract_chunks cc ON cc.id = fused.id
            JOIN public.contracts c ON c.id = cc.contract_id AND c.tenant_id = cc.tenant_id
            WHERE cc.tenant_id = CAST(:tid AS uuid)
            ORDER BY fused.score DESC, cc.id LIMIT :top_k
        """),
            {
                "vec": vec,
                "tid": tid,
                "vendor": vendor_name,
                "query": query_text,
                "candidate_limit": max(20, top_k * 4),
                "top_k": top_k,
            },
        )
        retrieved_at = datetime.now(UTC).isoformat()
        rows = []
        for row in result.mappings():
            item = dict(row)
            item["tenant_id"] = str(item["tenant_id"])
            similarity = item["similarity_score"]
            item["similarity_score"] = (
                to_decimal_str(Decimal(str(similarity)), 4)
                if similarity is not None
                else "0.0000"
            )
            item["retrieved_at"] = retrieved_at
            rows.append(item)
        return rows
