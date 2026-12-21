"""PostgreSQL/pgvector policy-clause indexing and cosine retrieval."""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

from claimsense.contracts import ClauseHit
from claimsense.data import DATA_DIR
from claimsense.database import get_pool
from claimsense.embedding_client import configured_embedding_model, embed_texts
from claimsense.retrieval.clauses import ClauseIndex
from claimsense.seed import apply_migrations

logger = logging.getLogger(__name__)


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(format(value, ".9g") for value in vector) + "]"


def _clause_product(clause_id: str) -> str:
    return "GEN" if clause_id.startswith("GEN-") else clause_id.split("-", 1)[0]


async def ingest_policy_clauses(data_dir: Path = DATA_DIR, batch_size: int = 64) -> dict[str, int | str]:
    await apply_migrations()
    clauses = ClauseIndex(data_dir).clauses
    if not clauses:
        raise ValueError(f"No policy clauses found under {data_dir / 'policy_wordings'}")
    pool = await get_pool()
    model = configured_embedding_model()
    inserted = updated = skipped = 0
    clause_ids = [clause.clause_id for clause in clauses]
    configured_dimensions = os.getenv("EMBEDDING_DIMENSIONS")
    expected_dimensions = int(configured_dimensions) if configured_dimensions else None
    for start in range(0, len(clauses), batch_size):
        batch = clauses[start:start + batch_size]
        existing_rows = await pool.fetch(
            "SELECT clause_id,content_hash,embedding_model,embedding_dimensions FROM policy_clause_embeddings WHERE clause_id=ANY($1::text[])",
            [clause.clause_id for clause in batch],
        )
        existing_by_id = {row["clause_id"]: row for row in existing_rows}
        pending = []
        hashes = {}
        for clause in batch:
            content_hash = hashlib.sha256(f"{clause.title}\n{clause.text}".encode("utf-8")).hexdigest()
            hashes[clause.clause_id] = content_hash
            existing = existing_by_id.get(clause.clause_id)
            if existing and existing["content_hash"] == content_hash and existing["embedding_model"] == model and (
                expected_dimensions is None or existing["embedding_dimensions"] == expected_dimensions
            ):
                skipped += 1
            else:
                pending.append(clause)
        if not pending:
            continue
        vectors = await embed_texts([f"{clause.title}\n{clause.text}" for clause in pending])
        async with pool.acquire() as connection, connection.transaction():
            for clause, vector in zip(pending, vectors, strict=True):
                content_hash = hashes[clause.clause_id]
                existing = existing_by_id.get(clause.clause_id)
                await connection.execute("""INSERT INTO policy_clause_embeddings
                    (clause_id,product,title,clause_text,content_hash,embedding_model,embedding_dimensions,embedding)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8::vector)
                    ON CONFLICT (clause_id) DO UPDATE SET product=EXCLUDED.product,title=EXCLUDED.title,
                    clause_text=EXCLUDED.clause_text,content_hash=EXCLUDED.content_hash,
                    embedding_model=EXCLUDED.embedding_model,embedding_dimensions=EXCLUDED.embedding_dimensions,
                    embedding=EXCLUDED.embedding,updated_at=now()""",
                    clause.clause_id, _clause_product(clause.clause_id), clause.title, clause.text,
                    content_hash, model, len(vector), _vector_literal(vector))
                if existing:
                    updated += 1
                else:
                    inserted += 1
    deleted = await pool.fetchval("""WITH removed AS (
        DELETE FROM policy_clause_embeddings WHERE NOT (clause_id=ANY($1::text[])) RETURNING 1
        ) SELECT count(*) FROM removed""", clause_ids)
    return {"model": model, "inserted": inserted, "updated": updated, "skipped": skipped, "deleted": int(deleted)}


async def search_policy_clauses(
    query: str,
    product: str | None = None,
    k: int = 5,
    data_dir: Path = DATA_DIR,
) -> list[ClauseHit]:
    fallback = ClauseIndex(data_dir)
    strategy = os.getenv("RETRIEVAL_STRATEGY", "pgvector").strip().lower()
    if strategy in {"bm25", "keyword"} or not os.getenv("DATABASE_URL"):
        return fallback.search_clauses(query, product=product, k=k)
    try:
        vectors = await embed_texts([query])
        vector = vectors[0]
        pool = await get_pool()
        candidate_limit = max(k * 4, k)
        rows = await pool.fetch("""WITH eligible AS (
                SELECT clause_id,title,clause_text,embedding,search_vector,
                       ts_rank_cd(search_vector, plainto_tsquery('english',$2)) AS text_score
                FROM policy_clause_embeddings
                WHERE ($3::text IS NULL OR product=$3 OR product='GEN')
                  AND embedding_model=$4 AND embedding_dimensions=$5
            ), vector_ranked AS (
                SELECT clause_id,title,clause_text,
                       row_number() OVER (ORDER BY embedding <=> $1::vector,clause_id) AS vector_rank
                FROM eligible ORDER BY embedding <=> $1::vector,clause_id LIMIT $6
            ), text_ranked AS (
                SELECT clause_id,
                       row_number() OVER (ORDER BY text_score DESC,clause_id) AS text_rank
                FROM eligible WHERE search_vector @@ plainto_tsquery('english',$2)
                ORDER BY text_score DESC,clause_id LIMIT $6
            ), fused AS (
                SELECT coalesce(v.clause_id,t.clause_id) AS clause_id,
                       coalesce(v.title,e.title) AS title,coalesce(v.clause_text,e.clause_text) AS clause_text,
                       1.0/(60+coalesce(v.vector_rank,1000000))
                         + coalesce(1.0/(60+t.text_rank),0) AS score
                FROM vector_ranked v FULL OUTER JOIN text_ranked t USING(clause_id)
                JOIN eligible e ON e.clause_id=coalesce(v.clause_id,t.clause_id)
            )
            SELECT clause_id,title,clause_text,score FROM fused
            ORDER BY score DESC,clause_id LIMIT $7""",
            _vector_literal(vector), query, product, configured_embedding_model(), len(vector), candidate_limit, k)
        if rows:
            return [ClauseHit(clause_id=row["clause_id"], title=row["title"], text=row["clause_text"], score=float(row["score"])) for row in rows]
    except Exception as exc:
        logger.warning("pgvector search unavailable; using BM25 fallback (%s)", type(exc).__name__)
    return fallback.search_clauses(query, product=product, k=k)