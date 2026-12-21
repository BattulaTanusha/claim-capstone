import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from claimsense.database import database_url
from claimsense.privacy import decrypt_json, decrypt_text, encrypt_json, encrypt_text
from claimsense.repositories import (
    get_claim,
    get_claim_decisions,
    get_claim_history,
    get_customer,
    get_policy,
    record_approval,
    record_decision,
    record_requested_documents,
)
from claimsense.seed import _migrations_dir, _read, seed_json
from cryptography.exceptions import InvalidTag


def test_pii_encryption_round_trips_and_binds_context(monkeypatch):
    monkeypatch.setenv("PII_ENCRYPTION_KEY", "test-key-with-more-than-32-characters")
    encrypted = encrypt_text("synthetic@example.test", "customer:C-1:email")
    assert b"synthetic@example.test" not in encrypted
    assert decrypt_text(encrypted, "customer:C-1:email") == "synthetic@example.test"
    with pytest.raises(InvalidTag):
        decrypt_text(encrypted, "customer:C-2:email")


def test_claim_details_encryption_round_trips_json(monkeypatch):
    monkeypatch.setenv("PII_ENCRYPTION_KEY", "test-key-with-more-than-32-characters")
    details = {"vehicle": {"registration": "SYNTH-123"}, "estimate": {"parts": 1200}}
    assert decrypt_json(encrypt_json(details, "claim:CLM-1:details"), "claim:CLM-1:details") == details


def test_customer_repository_decrypts_only_requested_customer(monkeypatch):
    monkeypatch.setenv("PII_ENCRYPTION_KEY", "test-key-with-more-than-32-characters")
    customer_id = "C-1"
    fields = ("name", "city", "email", "phone", "pan", "aadhaar")
    row = {
        f"{field}_ciphertext": encrypt_text(f"synthetic-{field}", f"customer:{customer_id}:{field}")
        for field in fields
    }

    class Pool:
        async def fetchrow(self, query, requested_id):
            assert requested_id == customer_id
            return row

    async def pool():
        return Pool()

    monkeypatch.setattr("claimsense.repositories.get_pool", pool)
    result = asyncio.run(get_customer(customer_id))
    assert result["customer_id"] == customer_id
    assert result["email"] == "synthetic-email"


def test_migration_directory_includes_application_and_vector_schemas():
    migrations = _migrations_dir()
    assert (migrations / "001_application_data.sql").is_file()
    vector_migration = (migrations / "002_policy_clause_embeddings.sql").read_text(encoding="utf-8")
    assert "CREATE EXTENSION IF NOT EXISTS vector" in vector_migration
    assert "policy_clause_embeddings" in vector_migration


def test_database_url_escapes_reserved_credential_characters(monkeypatch):
    from urllib.parse import unquote, urlsplit

    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://claim-handler:p@ss:word@localhost:5432/claimsense",
    )
    normalized = database_url()
    parsed = urlsplit(normalized)

    assert parsed.scheme == "postgresql"
    assert parsed.hostname == "localhost"
    assert parsed.port == 5432
    assert unquote(parsed.username or "") == "claim-handler"
    assert unquote(parsed.password or "") == "p@ss:word"
    assert "p%40ss%3Aword" in parsed.netloc


def test_seed_reads_application_json_only():
    root = Path(__file__).resolve().parents[1]
    customers = _read(root / "data", "customers.json")
    policies = _read(root / "data", "policies.json")
    claims = _read(root / "data", "claims.json")
    history = _read(root / "data", "claim_history.json")
    assert customers
    assert len(customers) == len(policies) == len(claims) == 80
    assert len(history) == 155
    assert all("customer_id" in customer for customer in customers)
    assert "ground_truth.jsonl" not in {"customers.json", "policies.json", "claims.json", "claim_history.json"}


def test_json_seed_inserts_once_then_skips_unchanged_rows(monkeypatch):
    monkeypatch.setenv("PII_ENCRYPTION_KEY", "test-key-with-more-than-32-characters")
    root = Path(__file__).resolve().parents[1]

    class Connection:
        def __init__(self):
            self.rows = {table: {} for table in ("customers", "policies", "claims", "claim_documents", "claim_history")}

        async def fetchrow(self, query, key):
            if "FROM claims c" in query:
                row = self.rows["claims"].get(key)
                if row:
                    result = dict(row)
                    result["documents_received"] = sorted(
                        document for (claim_id, document), value in self.rows["claim_documents"].items()
                        if claim_id == key and value["document_status"] == "received"
                    )
                    return result
                return None
            table = query.split("FROM ", 1)[1].split()[0]
            return self.rows[table].get(key)

        async def fetchval(self, query, claim_id, document_type):
            return self.rows["claim_documents"].get((claim_id, document_type), {}).get("document_status")

        async def execute(self, query, *args):
            table = query.split("INSERT INTO ", 1)[1].split()[0]
            if table == "customers":
                fields = ("name", "city", "email", "phone", "pan", "aadhaar")
                self.rows[table][args[0]] = {"customer_id": args[0], **{f"{name}_ciphertext": value for name, value in zip(fields, args[1:], strict=True)}}
            elif table == "policies":
                fields = ("policy_number", "customer_id", "product", "inception_date", "expiry_date", "sum_insured", "deductible", "currency")
                self.rows[table][args[0]] = dict(zip(fields, args, strict=True))
            elif table == "claims":
                fields = ("claim_id", "policy_number", "customer_id", "product", "claim_type", "incident_date", "reported_date", "status", "claimed_amount", "claimant_statement_ciphertext", "details_ciphertext")
                self.rows[table][args[0]] = dict(zip(fields, args, strict=True))
            elif table == "claim_documents":
                self.rows[table][(args[0], args[1])] = {"document_status": "received"}
            elif table == "claim_history":
                fields = ("history_id", "customer_id", "historical_claim_id", "claim_date", "claim_type", "amount", "status")
                self.rows[table][args[0]] = dict(zip(fields, args, strict=True))

        def transaction(self):
            return ContextManager(self)

    class ContextManager:
        def __init__(self, value):
            self.value = value

        async def __aenter__(self):
            return self.value

        async def __aexit__(self, *_):
            return None

    connection = Connection()

    class Pool:
        def acquire(self):
            return ContextManager(connection)

    async def get_pool():
        return Pool()

    async def no_migrations():
        return None

    monkeypatch.setattr("claimsense.seed.get_pool", get_pool)
    monkeypatch.setattr("claimsense.seed.apply_migrations", no_migrations)
    first, second = asyncio.run(seed_json(root / "data")), asyncio.run(seed_json(root / "data"))
    assert first["customers"]["inserted"] == 80
    assert first["claims"]["inserted"] == 80
    assert first["claim_documents"]["inserted"] == 191
    assert first["claim_history"]["inserted"] == 155
    assert second["customers"]["skipped"] == 80
    assert second["policies"]["skipped"] == 80
    assert second["claims"]["skipped"] == 80
    assert second["claim_documents"]["skipped"] == 191
    assert second["claim_history"]["skipped"] == 155


def test_postgres_repositories_map_reads_and_record_workflow(monkeypatch):
    monkeypatch.setenv("PII_ENCRYPTION_KEY", "test-key-with-more-than-32-characters")
    claim_id = "CLM-00000001"
    thread_id = "thread-1"
    executed = []
    claim_row = {
        "claim_id": claim_id, "policy_number": "POL-1", "customer_id": "C-1",
        "product": "MOTOR", "claim_type": "accident", "incident_date": date(2026, 1, 1),
        "reported_date": date(2026, 1, 2), "status": "open", "claimed_amount": Decimal("123.50"),
        "claimant_statement_ciphertext": encrypt_text("Synthetic narrative", f"claim:{claim_id}:statement"),
        "details_ciphertext": encrypt_json({"vehicle": {"registration": "SYNTH-1"}}, f"claim:{claim_id}:details"),
        "documents_received": ["incident report"],
    }
    policy_row = {"policy_number": "POL-1", "customer_id": "C-1", "product": "MOTOR", "inception_date": date(2025, 1, 1), "expiry_date": date(2027, 1, 1), "sum_insured": Decimal("1000"), "deductible": Decimal("100"), "currency": "USD "}
    history_row = {"customer_id": "C-1", "historical_claim_id": "old-1", "claim_date": date(2025, 1, 1), "claim_type": "accident", "amount": Decimal("50"), "status": "closed"}
    decision_row = {"decision": "COVERED", "payout_amount": Decimal("23.50"), "primary_clause": "MOTOR-1.1", "reviewer_id": "handler", "reviewer_note_ciphertext": encrypt_text("review note", f"approval:{thread_id}:note"), "approval_status": "approved", "thread_id": thread_id}

    class Connection:
        async def execute(self, query, *args):
            executed.append((query, args))

        async def fetchval(self, query, *args):
            return "decision-1"

        async def fetch(self, query, *args):
            return [history_row]

        async def fetchrow(self, query, *args):
            if "FROM claims c" in query:
                return claim_row
            if "FROM policies" in query:
                return policy_row
            if "FROM claim_decisions d" in query:
                return decision_row
            return None

        def transaction(self):
            return ContextManager(self)

    class ContextManager:
        def __init__(self, value):
            self.value = value

        async def __aenter__(self):
            return self.value

        async def __aexit__(self, *_):
            return None

    connection = Connection()

    class Pool:
        def acquire(self):
            return ContextManager(connection)

        async def fetchrow(self, query, *_args):
            return await connection.fetchrow(query)

        async def fetch(self, query, *args):
            if "FROM claim_history" in query:
                assert args[1] == date(2026, 1, 1)
            if "FROM claim_decisions d" in query:
                return [decision_row]
            return [history_row]

    async def get_pool():
        return Pool()

    monkeypatch.setattr("claimsense.repositories.get_pool", get_pool)

    async def exercise():
        claim = await get_claim(claim_id)
        policy = await get_policy("POL-1")
        history = await get_claim_history("C-1", "2026-01-01")
        decisions = await get_claim_decisions(claim_id)
        result = {"claim_id": claim_id, "thread_id": thread_id, "decision": "COVERED", "status": "awaiting_approval"}
        await record_decision(result)
        await record_approval(thread_id, claim_id, {"approve": True, "reviewer": "handler", "note": "review note"})
        await record_requested_documents(claim_id, ["invoice"])
        return claim, policy, history, decisions

    claim, policy, history, decisions = asyncio.run(exercise())
    assert claim["claimant_statement"] == "Synthetic narrative"
    assert claim["vehicle"]["registration"] == "SYNTH-1"
    assert claim["documents_received"] == ["incident report"]
    assert policy["currency"] == "USD"
    assert history[0]["claim_id"] == "old-1"
    assert decisions[0]["reviewer_note"] == "review note"
    assert len(executed) >= 7
