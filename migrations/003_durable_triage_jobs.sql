CREATE TABLE IF NOT EXISTS triage_jobs (
    job_id UUID PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims(claim_id),
    requested_by TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    thread_id TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL CHECK (state IN (
        'QUEUED', 'RUNNING', 'AWAITING_APPROVAL', 'RESUME_QUEUED',
        'COMPLETED', 'FAILED', 'CANCELLED'
    )),
    work_type TEXT NOT NULL DEFAULT 'triage' CHECK (work_type IN ('triage', 'resume')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    result JSONB,
    error_message TEXT,
    lease_owner TEXT,
    lease_expires_at TIMESTAMPTZ,
    cancel_requested BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    UNIQUE (requested_by, idempotency_key)
);

CREATE TABLE IF NOT EXISTS triage_outbox_messages (
    message_id UUID PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES triage_jobs(job_id) ON DELETE CASCADE,
    work_type TEXT NOT NULL CHECK (work_type IN ('triage', 'resume')),
    payload JSONB NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'published')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS triage_events (
    event_id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES triage_jobs(job_id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    node TEXT,
    status TEXT,
    message TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS triage_dead_letters (
    dead_letter_id UUID PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES triage_jobs(job_id),
    work_type TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    error_message TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_triage_jobs_state_lease
    ON triage_jobs(state, lease_expires_at);
CREATE INDEX IF NOT EXISTS ix_triage_outbox_pending
    ON triage_outbox_messages(available_at, created_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS ix_triage_events_job_event
    ON triage_events(job_id, event_id);