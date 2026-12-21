import asyncio
import json
import os
from pathlib import Path

import pytest

from claimsense.database import close_pool, get_pool
from claimsense.repositories import get_claim_decisions, record_approval, record_decision
from claimsense.retrieval import vector_store
from claimsense.seed import seed_json


DATABASE_URL = os.getenv("CLAIMSENSE_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="Set CLAIMSENSE_TEST_DATABASE_URL to a dedicated disposable PostgreSQL database")


def test_postgres_migration_seed_and_decision_workflow(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL or "")
    monkeypatch.setenv("PII_ENCRYPTION_KEY", "integration-test-key-with-more-than-32-characters")
    monkeypatch.setenv("CLAIMSENSE_MIGRATIONS_DIR", str(root / "migrations"))

    async def verify():
        first = await seed_json(root / "data")
        second = await seed_json(root / "data")
        assert first["customers"]["inserted"] == 80
        assert first["claims"]["inserted"] == 80
        assert first["claim_history"]["inserted"] == 155
        assert second["customers"]["skipped"] == 80
        assert second["claims"]["skipped"] == 80
        assert second["claim_history"]["skipped"] == 155

        claim = json.loads((root / "data" / "claims.json").read_text(encoding="utf-8"))[0]
        result = {
            "claim_id": claim["claim_id"], "thread_id": "postgres-integration-thread",
            "decision": "COVERED", "payout_amount": 1, "primary_clause": "MOTOR-1.1",
            "status": "awaiting_approval", "rationale": "Integration-test decision",
        }
        await record_decision(result)
        pending = (await get_claim_decisions(claim["claim_id"]))[0]
        assert pending["approval_status"] == "pending"
        await record_approval(result["thread_id"], claim["claim_id"], {
            "approve": True, "reviewer": "integration-handler", "note": "sensitive test note",
        })
        pool = await get_pool()
        approval = await pool.fetchrow("SELECT reviewer_note_ciphertext FROM claim_approvals WHERE thread_id=$1", result["thread_id"])
        assert b"sensitive test note" not in approval["reviewer_note_ciphertext"]
        assert await pool.fetchval("SELECT count(*) FROM audit_logs WHERE details::text LIKE '%sensitive test note%'") == 0
        saved = next(item for item in await get_claim_decisions(claim["claim_id"]) if item["thread_id"] == result["thread_id"])
        assert saved["approval_status"] == "approved"
        assert saved["reviewer_note"] == "sensitive test note"

        monkeypatch.setenv("EMBEDDING_MODEL", "integration-vector-test")
        monkeypatch.setenv("EMBEDDING_DIMENSIONS", "3")

        async def fake_embeddings(texts):
            return [[1.0, 0.0, 0.0] for _ in texts]

        monkeypatch.setattr(vector_store, "embed_texts", fake_embeddings)
        first_vectors = await vector_store.ingest_policy_clauses(root / "data")
        second_vectors = await vector_store.ingest_policy_clauses(root / "data")
        assert first_vectors["inserted"] > 0
        assert second_vectors["skipped"] == first_vectors["inserted"]
        hits = await vector_store.search_policy_clauses("coverage test", product="MOTOR", k=4, data_dir=root / "data")
        assert hits
        assert all(hit.clause_id.startswith(("MOTOR-", "GEN-")) for hit in hits)
        await close_pool()

    asyncio.run(verify())
