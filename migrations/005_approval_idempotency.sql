ALTER TABLE triage_jobs
    ADD COLUMN IF NOT EXISTS approval_idempotency_key TEXT,
    ADD COLUMN IF NOT EXISTS approval_payload_hash TEXT;