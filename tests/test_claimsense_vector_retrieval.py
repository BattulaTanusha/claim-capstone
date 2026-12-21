import asyncio
import hashlib
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from claimsense.embedding_client import embed_texts
from claimsense.contracts import ClauseHit
from claimsense.retrieval import vector_store
from claimsense.retrieval.clauses import ClauseIndex


def test_vector_literal_and_product_mapping():
    assert vector_store._vector_literal([0.25, -0.5, 1]) == "[0.25,-0.5,1]"
    assert vector_store._clause_product("GEN-1.1") == "GEN"
    assert vector_store._clause_product("MOTOR-4.1") == "MOTOR"


def test_search_uses_pgvector_cosine_query(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setenv("RETRIEVAL_STRATEGY", "pgvector")
    monkeypatch.setenv("EMBEDDING_MODEL", "test-embedding-model")
    calls = {}

    async def embeddings(texts):
        assert texts == ["coverage question"]
        return [[0.1, 0.2, 0.3]]

    class Pool:
        async def fetch(self, query, vector, search_query, product, model, dimensions, candidate_limit, limit):
            calls.update({"query": query, "vector": vector, "search_query": search_query,
                          "product": product, "model": model, "dimensions": dimensions,
                          "candidate_limit": candidate_limit, "limit": limit})
            return [{"clause_id": "MOTOR-1.1", "title": "Coverage", "clause_text": "Covered event terms.", "score": 0.91}]

    async def get_pool():
        return Pool()

    monkeypatch.setattr(vector_store, "embed_texts", embeddings)
    monkeypatch.setattr(vector_store, "get_pool", get_pool)
    hits = asyncio.run(vector_store.search_policy_clauses("coverage question", product="MOTOR", k=4))
    assert hits[0].clause_id == "MOTOR-1.1"
    assert hits[0].score == 0.91
    assert "<=> $1::vector" in calls["query"]
    assert calls["vector"] == "[0.1,0.2,0.3]"
    assert calls["search_query"] == "coverage question"
    assert (calls["product"], calls["model"], calls["dimensions"], calls["candidate_limit"], calls["limit"]) == ("MOTOR", "test-embedding-model", 3, 16, 4)


def test_search_can_use_bm25_strategy_without_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RETRIEVAL_STRATEGY", "bm25")
    monkeypatch.setattr(vector_store, "embed_texts", lambda _: (_ for _ in ()).throw(AssertionError("embedding should not run")))
    hits = asyncio.run(vector_store.search_policy_clauses("alcohol under influence driver", product="MOTOR", k=3))
    assert hits
    assert all(hit.clause_id.startswith(("MOTOR-", "GEN-")) for hit in hits)


def test_embedding_client_orders_results_and_sends_dimensions(monkeypatch):
    monkeypatch.setenv("EMBEDDING_BASE_URL", "https://embedding.example/v1")
    monkeypatch.setenv("EMBEDDING_MODEL", "test-model")
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "2")
    monkeypatch.setenv("EMBEDDING_API_KEY", "test-key")
    request = {}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"data": [
                {"index": 1, "embedding": [0.0, 1.0]},
                {"index": 0, "embedding": [1.0, 0.0]},
            ]}

    class Client:
        def __init__(self, timeout):
            assert timeout == 60.0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, url, headers, json):
            request.update({"url": url, "headers": headers, "json": json})
            return Response()

    monkeypatch.setattr("claimsense.embedding_client.httpx.AsyncClient", Client)
    vectors = asyncio.run(embed_texts(["first", "second"]))
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]
    assert request["url"] == "https://embedding.example/v1/embeddings"
    assert request["headers"]["Authorization"] == "Bearer test-key"
    assert request["json"] == {"model": "test-model", "input": ["first", "second"], "dimensions": 2}


def test_ingestion_skips_unchanged_clauses_before_embedding(monkeypatch):
    monkeypatch.setenv("EMBEDDING_MODEL", "test-model")
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "3")
    clauses = ClauseIndex().clauses

    class Pool:
        async def fetch(self, query, clause_ids):
            by_id = {clause.clause_id: clause for clause in clauses}
            return [{
                "clause_id": clause_id,
                "content_hash": hashlib.sha256(f"{by_id[clause_id].title}\n{by_id[clause_id].text}".encode()).hexdigest(),
                "embedding_model": "test-model",
                "embedding_dimensions": 3,
            } for clause_id in clause_ids]

        async def fetchval(self, query, clause_ids):
            assert "DELETE FROM policy_clause_embeddings" in query
            assert len(clause_ids) == len(clauses)
            return 0

    async def get_pool():
        return Pool()

    async def no_embeddings(_):
        raise AssertionError("unchanged clauses must not be re-embedded")

    async def no_migrations():
        return None

    monkeypatch.setattr(vector_store, "get_pool", get_pool)
    monkeypatch.setattr(vector_store, "embed_texts", no_embeddings)
    monkeypatch.setattr(vector_store, "apply_migrations", no_migrations)
    result = asyncio.run(vector_store.ingest_policy_clauses())
    assert result["skipped"] == len(clauses)
    assert result["inserted"] == result["updated"] == 0
    assert result["deleted"] == 0


def test_ingestion_inserts_new_vector_and_removes_stale_rows(monkeypatch, tmp_path):
    clause = ClauseHit(clause_id="MOTOR-1.1", title="Coverage", text="A covered event.")

    async def no_migrations():
        return None

    monkeypatch.setattr(vector_store, "ClauseIndex", lambda _path: SimpleNamespace(clauses=[clause]))
    monkeypatch.setattr(vector_store, "apply_migrations", no_migrations)
    monkeypatch.setattr(vector_store, "configured_embedding_model", lambda: "test-model")
    monkeypatch.setattr(vector_store, "embed_texts", lambda texts: asyncio.sleep(0, result=[[0.2, 0.3]]))
    writes = []

    class Connection:
        async def execute(self, query, *args):
            writes.append((query, args))

        def transaction(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    class Pool:
        async def fetch(self, query, clause_ids):
            return []

        def acquire(self):
            return Connection()

        async def fetchval(self, query, clause_ids):
            return 2

    async def get_pool():
        return Pool()

    monkeypatch.setattr(vector_store, "get_pool", get_pool)
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "2")
    result = asyncio.run(vector_store.ingest_policy_clauses(tmp_path))
    assert result == {"model": "test-model", "inserted": 1, "updated": 0, "skipped": 0, "deleted": 2}
    assert writes[0][1][0:6] == ("MOTOR-1.1", "MOTOR", "Coverage", "A covered event.", hashlib.sha256(b"Coverage\nA covered event.").hexdigest(), "test-model")
    assert writes[0][1][-1] == "[0.2,0.3]"


def test_vector_search_falls_back_to_bm25_when_embedding_fails(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setenv("RETRIEVAL_STRATEGY", "pgvector")

    async def broken_embeddings(_):
        raise RuntimeError("embedding service unavailable")

    monkeypatch.setattr(vector_store, "embed_texts", broken_embeddings)
    hits = asyncio.run(vector_store.search_policy_clauses("alcohol under influence driver", product="MOTOR", k=3))
    assert hits
    assert all(hit.clause_id.startswith(("MOTOR-", "GEN-")) for hit in hits)


def test_embedding_client_rejects_mismatched_response_dimensions(monkeypatch):
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "3")

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"data": [{"index": 0, "embedding": [0.1, 0.2]}]}

    class Client:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def post(self, *_args, **_kwargs):
            return Response()

    monkeypatch.setattr("claimsense.embedding_client.httpx.AsyncClient", Client)
    with pytest.raises(ValueError, match="dimension"):
        asyncio.run(embed_texts(["text"]))
