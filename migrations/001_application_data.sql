CREATE TABLE IF NOT EXISTS customers (
    customer_id TEXT PRIMARY KEY,
    name_ciphertext BYTEA NOT NULL,
    city_ciphertext BYTEA NOT NULL,
    email_ciphertext BYTEA NOT NULL,
    phone_ciphertext BYTEA NOT NULL,
    pan_ciphertext BYTEA NOT NULL,
    aadhaar_ciphertext BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS policies (
    policy_number TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(customer_id),
    product TEXT NOT NULL CHECK (product IN ('MOTOR', 'HOME', 'TRAVEL')),
    inception_date DATE NOT NULL,
    expiry_date DATE NOT NULL,
    sum_insured NUMERIC(14, 2) NOT NULL CHECK (sum_insured >= 0),
    deductible NUMERIC(14, 2) NOT NULL CHECK (deductible >= 0),
    currency CHAR(3) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (expiry_date >= inception_date)
);

CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY,
    policy_number TEXT NOT NULL REFERENCES policies(policy_number),
    customer_id TEXT NOT NULL REFERENCES customers(customer_id),
    product TEXT NOT NULL CHECK (product IN ('MOTOR', 'HOME', 'TRAVEL')),
    claim_type TEXT NOT NULL,
    incident_date DATE NOT NULL,
    reported_date DATE NOT NULL,
    status TEXT NOT NULL,
    claimed_amount NUMERIC(14, 2) NOT NULL CHECK (claimed_amount >= 0),
    claimant_statement_ciphertext BYTEA NOT NULL,
    details_ciphertext BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS claim_documents (
    claim_document_id UUID PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims(claim_id) ON DELETE CASCADE,
    document_type TEXT NOT NULL,
    document_status TEXT NOT NULL DEFAULT 'received'
        CHECK (document_status IN ('received', 'requested', 'rejected')),
    file_reference TEXT,
    received_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (claim_id, document_type)
);

CREATE TABLE IF NOT EXISTS claim_history (
    history_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(customer_id),
    historical_claim_id TEXT NOT NULL,
    claim_date DATE NOT NULL,
    claim_type TEXT NOT NULL,
    amount NUMERIC(14, 2) NOT NULL CHECK (amount >= 0),
    status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (customer_id, historical_claim_id)
);

CREATE TABLE IF NOT EXISTS claim_decisions (
    decision_id UUID PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims(claim_id),
    thread_id TEXT NOT NULL UNIQUE,
    decision TEXT NOT NULL CHECK (decision IN ('COVERED', 'NOT_COVERED', 'NEEDS_INFO', 'REFER_SIU')),
    payout_amount NUMERIC(14, 2) NOT NULL DEFAULT 0 CHECK (payout_amount >= 0),
    primary_clause TEXT NOT NULL,
    cited_clauses TEXT[] NOT NULL DEFAULT '{}',
    missing_documents TEXT[] NOT NULL DEFAULT '{}',
    payout_breakdown JSONB NOT NULL DEFAULT '{}',
    rationale TEXT NOT NULL,
    decision_status TEXT NOT NULL,
    guard_codes TEXT[] NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS claim_approvals (
    approval_id UUID PRIMARY KEY,
    decision_id UUID NOT NULL UNIQUE REFERENCES claim_decisions(decision_id) ON DELETE CASCADE,
    claim_id TEXT NOT NULL REFERENCES claims(claim_id),
    thread_id TEXT NOT NULL UNIQUE,
    approval_status TEXT NOT NULL CHECK (approval_status IN ('pending', 'approved', 'rejected')),
    reviewer_id TEXT,
    reviewer_note_ciphertext BYTEA NOT NULL,
    payout_override NUMERIC(14, 2) CHECK (payout_override IS NULL OR payout_override >= 0),
    requested_by TEXT NOT NULL,
    requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    responded_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_logs (
    audit_id UUID PRIMARY KEY,
    event_key TEXT NOT NULL UNIQUE,
    actor_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_policies_customer_id ON policies(customer_id);
CREATE INDEX IF NOT EXISTS ix_claims_customer_status ON claims(customer_id, status);
CREATE INDEX IF NOT EXISTS ix_claims_policy_number ON claims(policy_number);
CREATE INDEX IF NOT EXISTS ix_claims_incident_date ON claims(incident_date);
CREATE INDEX IF NOT EXISTS ix_claim_documents_claim_id ON claim_documents(claim_id);
CREATE INDEX IF NOT EXISTS ix_claim_history_customer_date ON claim_history(customer_id, claim_date DESC);
CREATE INDEX IF NOT EXISTS ix_claim_decisions_claim_created ON claim_decisions(claim_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_claim_approvals_claim_status ON claim_approvals(claim_id, approval_status);
CREATE INDEX IF NOT EXISTS ix_audit_logs_entity_created ON audit_logs(entity_type, entity_id, created_at DESC);