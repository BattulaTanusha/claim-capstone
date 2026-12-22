CREATE TABLE IF NOT EXISTS claim_intelligence_jobs (
    task_id UUID PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims(claim_id),
    agent_type TEXT NOT NULL CHECK (agent_type IN ('leakage', 'relationship')),
    input_version TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    primary_decision TEXT NOT NULL CHECK (
        primary_decision IN ('COVERED', 'NOT_COVERED', 'NEEDS_INFO', 'REFER_SIU')
    ),
    primary_payout BIGINT CHECK (primary_payout IS NULL OR primary_payout >= 0),
    status TEXT NOT NULL CHECK (status IN (
        'queued', 'running', 'completed', 'not_applicable',
        'insufficient_data', 'no_relationships', 'failed', 'timed_out'
    )),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    error_code TEXT,
    requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    UNIQUE (claim_id, agent_type, input_version)
);

CREATE TABLE IF NOT EXISTS claim_intelligence_outbox_messages (
    message_id UUID PRIMARY KEY,
    task_id UUID NOT NULL REFERENCES claim_intelligence_jobs(task_id) ON DELETE CASCADE,
    agent_type TEXT NOT NULL CHECK (agent_type IN ('leakage', 'relationship')),
    stream_name TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'published')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS claim_leakage_results (
    task_id UUID PRIMARY KEY REFERENCES claim_intelligence_jobs(task_id) ON DELETE CASCADE,
    result JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS claim_relationship_results (
    task_id UUID PRIMARY KEY REFERENCES claim_intelligence_jobs(task_id) ON DELETE CASCADE,
    result JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_claim_intelligence_claim_requested
    ON claim_intelligence_jobs(claim_id, agent_type, requested_at DESC);
CREATE INDEX IF NOT EXISTS ix_claim_intelligence_outbox_pending
    ON claim_intelligence_outbox_messages(agent_type, available_at, created_at)
    WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS ix_claims_product_claim_id
    ON claims(product, claim_id);
