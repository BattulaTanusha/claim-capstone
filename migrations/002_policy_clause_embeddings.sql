CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS policy_clause_embeddings (
    clause_id TEXT PRIMARY KEY,
    product TEXT NOT NULL CHECK (product IN ('MOTOR', 'HOME', 'TRAVEL', 'GEN')),
    title TEXT NOT NULL,
    clause_text TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    embedding_dimensions INTEGER NOT NULL CHECK (embedding_dimensions > 0),
    embedding vector NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (vector_dims(embedding) = embedding_dimensions)
);

CREATE INDEX IF NOT EXISTS ix_policy_clause_embeddings_product
    ON policy_clause_embeddings(product);
