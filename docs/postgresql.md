# PostgreSQL Application Database

ClaimSense uses PostgreSQL for application records, durable triage jobs, pgvector policy-clause embeddings, and LangGraph checkpoints. The MCP action/idempotency outbox remains in `data/outbox/actions.sqlite`.

## Local Setup

1. Copy `.env.example` to the repository-root `.env` for Compose, or configure `backend/.env` for the host PostgreSQL setup script. Set `PII_ENCRYPTION_KEY`, embedding endpoint/model/dimensions/key, auth credentials, and three distinct MCP tokens. Preserve the encryption key. For host PostgreSQL, `setup_postgres.py` prompts securely for the `postgres` password.
	If you use both files (for example, Compose plus the host-run setup script), set `PII_ENCRYPTION_KEY` to the exact same value in both. The setup script encrypts imported PII with the key in `backend/.env`, while Compose services decrypt it with the key from the root `.env`; a mismatch causes PostgreSQL-backed MCP reads to fail with an authentication-tag error.
2. The host setup path requires PostgreSQL 18 with the `vector` extension files installed. Run `uv run python scripts/setup_postgres.py`; it verifies the server version, creates `claimsense` only if absent, applies all migrations and imports the JSON files, then stores embeddings.
3. For containerized PostgreSQL, start the pgvector-enabled service with `docker compose up --build -d`, then run `uv run python scripts/setup_postgres.py --port 5433 --user claimsense`. Put `PII_ENCRYPTION_KEY` in `backend/.env` for this host-run setup script. Enter the configured Compose PostgreSQL password at the prompt.
4. The importer reads `customers.json`, `policies.json`, `claims.json`, and `claim_history.json`; it never opens `ground_truth.jsonl`. Check `http://localhost:8000/health`; database checks should be true.

If the host PostgreSQL installation does not include pgvector, install the pgvector extension package that matches PostgreSQL 18 and restart the server before running setup. The migration uses `CREATE EXTENSION vector`; it will fail clearly if the server extension is unavailable.

The Compose PostgreSQL server is published on `127.0.0.1:5433`, avoiding any existing local listener on port 5432. The database uses the named volume `claimsense-postgres`. Do not point this importer at another project's database.

## Verification SQL

Run in DBeaver or `psql` after import:

```sql
SELECT version, applied_at FROM schema_migrations ORDER BY version;

SELECT 'customers' AS entity, count(*) FROM customers
UNION ALL SELECT 'policies', count(*) FROM policies
UNION ALL SELECT 'claims', count(*) FROM claims
UNION ALL SELECT 'claim_documents', count(*) FROM claim_documents
UNION ALL SELECT 'claim_history', count(*) FROM claim_history
UNION ALL SELECT 'claim_decisions', count(*) FROM claim_decisions
UNION ALL SELECT 'claim_approvals', count(*) FROM claim_approvals
UNION ALL SELECT 'audit_logs', count(*) FROM audit_logs
UNION ALL SELECT 'policy_clause_embeddings', count(*) FROM policy_clause_embeddings
ORDER BY entity;

SELECT clause_id, product, embedding_model, embedding_dimensions
FROM policy_clause_embeddings ORDER BY clause_id LIMIT 10;

SELECT table_name FROM information_schema.tables
WHERE table_schema = current_schema()
ORDER BY table_name;

SELECT table_name
FROM information_schema.tables
WHERE table_schema = 'public'
	AND table_name IN (
		'triage_jobs', 'triage_outbox_messages', 'triage_events', 'triage_dead_letters',
		'checkpoints', 'checkpoint_blobs', 'checkpoint_writes', 'checkpoint_migrations'
	)
ORDER BY table_name;

SELECT version, applied_at
FROM schema_migrations
WHERE version IN ('003_durable_triage_jobs', '004_policy_clause_hybrid_search', '005_approval_idempotency')
ORDER BY version;

SELECT job_id, claim_id, state, created_at, updated_at
FROM triage_jobs
ORDER BY created_at DESC
LIMIT 20;

SELECT column_name, data_type
FROM information_schema.columns
WHERE table_schema = current_schema() AND table_name = 'customers'
	AND column_name LIKE '%_ciphertext';

SELECT count(*) AS undersized_customer_ciphertexts
FROM customers
WHERE octet_length(name_ciphertext) < 28 OR octet_length(email_ciphertext) < 28;
```

The final query should return zero; AES-GCM stores a 12-byte nonce and 16-byte authentication tag in addition to the ciphertext. This is a coarse storage check, not an encryption audit. Application queries decrypt only the fields needed by the authenticated handler/agent. Vector rows have stable clause IDs; the verification query deliberately does not print vector values.

To inspect relationships, use DBeaver's ER Diagram on `customers`, `policies`, `claims`, `claim_documents`, `claim_history`, `claim_decisions`, `claim_approvals`, and `audit_logs`. The claim tables reference customers/policies; documents and decisions reference claims; approvals reference both claims and decisions. Audit rows are append-only event records keyed by an idempotency key.

## DBeaver Connection

Create a PostgreSQL connection with host `127.0.0.1`, port `5433`, database `claimsense`, and the `POSTGRES_USER` / `POSTGRES_PASSWORD` values from `.env`. Use SSL disabled for this local Compose-only connection. In pgAdmin, use the same host, port, database, and credentials, then expand `Schemas > public > Tables`. The checkpoint tables are created by the worker when it first processes a job; they may not exist immediately after setup or when only the API is running. `triage_jobs` and related job tables come from migration `003_durable_triage_jobs`; approval idempotency columns come from `005_approval_idempotency`. Do not query or expose ciphertext in application logs.

## Data Protection and Operations

`PII_ENCRYPTION_KEY` is required for importing and reading encrypted customer contact/identifier data and claim narratives/details. Store it separately from database backups and preserve it across restarts; losing it makes those fields unrecoverable. Rotate it only with an explicit re-encryption migration. Do not commit `.env` or use the sample values in a shared environment.

The importer is safe to rerun: identical rows are skipped, changed rows are updated, and new rows are inserted in a transaction. Vector ingestion also skips unchanged clause content/model/dimensions before calling the embedding API. After editing policy wordings, run `uv run python -m claimsense.ingest_policy_vectors`. Setup does not truncate tables or modify the SQLite MCP action outbox. Back up the PostgreSQL volume and the action outbox independently.

Automated API tests mock the repository boundary. A real PostgreSQL integration run is only valid against a dedicated ClaimSense development/test database; the unrelated local PostgreSQL services are not used by the test suite.
