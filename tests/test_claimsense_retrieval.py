import asyncio

from claimsense.retrieval.clauses import ClauseIndex
from claimsense.retrieval import vector_store
from claimsense.data import DATA_DIR

def test_clause_index_loads_clause_ids_and_product_filter():
    index=ClauseIndex(DATA_DIR)
    assert "GEN-3.1" in {c.clause_id for c in index.clauses}
    hits=index.search_clauses("alcohol under influence driver",product="MOTOR",k=5)
    assert hits and all(h.clause_id.startswith(("MOTOR-","GEN-")) for h in hits)


def test_postgres_retrieval_fuses_full_text_and_vector_rankings(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://test/test")
    monkeypatch.setenv("EMBEDDING_MODEL", "test-embedding-model")
    monkeypatch.setenv("RETRIEVAL_STRATEGY", "pgvector")

    async def fake_embed(texts):
        return [[0.1, 0.2, 0.3] for _ in texts]

    class FakePool:
        query = ""
        async def fetch(self, query, *args):
            self.query = query
            return [{"clause_id":"MOTOR-2.1","title":"Collision cover",
                     "clause_text":"Covered collision loss.","score":0.03}]

    pool = FakePool()
    async def fake_pool():
        return pool

    monkeypatch.setattr(vector_store, "embed_texts", fake_embed)
    monkeypatch.setattr(vector_store, "get_pool", fake_pool)
    hits = asyncio.run(vector_store.search_policy_clauses("collision cover", product="MOTOR", k=3))

    assert hits[0].clause_id == "MOTOR-2.1"
    assert "plainto_tsquery" in pool.query
    assert "vector_ranked" in pool.query
    assert "text_ranked" in pool.query
